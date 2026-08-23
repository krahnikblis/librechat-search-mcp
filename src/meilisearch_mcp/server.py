import asyncio
import contextvars
import json
import os
import re
from typing import Optional, Dict, Any, List, Union
from datetime import datetime
import mcp.types as types
from mcp.server import Server, NotificationOptions
from mcp.server.models import InitializationOptions
import mcp.server.stdio

DEFAULT_LIMIT = 3
MAX_LIMIT = 50
USER_ID_PATTERN = re.compile(r"^[^\x00-\x1f\x7f]{1,256}$")
_current_user: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "meilisearch_mcp_current_user", default=None
)
_current_request_metadata: contextvars.ContextVar[dict[str, str | None]] = (
    contextvars.ContextVar(
        "meilisearch_mcp_request_metadata",
        default={
            "conversation_id": None,
            "parent_message_id": None,
            "message_id": None,
        },
    )
)
_ID_PATTERN = re.compile(r"^[^\x00-\x1f\x7f]{1,256}$")
_REQUEST_HEADER_ALIASES = {
    "conversation_id": (b"x-conversation-id", b"conversation-id"),
    "parent_message_id": (b"x-parent-message-id", b"parent-message-id"),
    "message_id": (b"x-message-id", b"message-id"),
}

from .client import MeilisearchClient
from .logging import MCPLogger

logger = MCPLogger()


def _bounded_env_int(name: str, default: int, minimum: int, maximum: int) -> int:
    try:
        value = int(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default
    return max(minimum, min(value, maximum))


def _require_user() -> str:
    user = _current_user.get()
    if not user or not USER_ID_PATTERN.fullmatch(user.strip()):
        raise ValueError("Missing or malformed required User-Id header")
    return user.strip()


def _request_user_id(scope: dict) -> str | None:
    """Read one UTF-8 User-Id header without accepting ambiguous/malformed input."""
    values = [
        value for name, value in scope.get("headers", []) if name.lower() == b"user-id"
    ]
    if len(values) != 1:
        return None
    try:
        value = values[0].decode("utf-8")
    except UnicodeDecodeError:
        return None
    normalized = value.strip()
    # A comma can represent a folded duplicate header value. Reject it rather
    # than treating an ambiguous caller identity as a single principal.
    if not USER_ID_PATTERN.fullmatch(normalized) or "," in normalized:
        return None
    return normalized


def _request_metadata(scope: dict) -> dict[str, str | None]:
    """Extract safe request IDs; return values only to filtering, never logs."""
    result: dict[str, str | None] = {}
    for field, aliases in _REQUEST_HEADER_ALIASES.items():
        values = [
            value for name, value in scope.get("headers", []) if name.lower() in aliases
        ]
        if len(values) != 1:
            result[field] = None
            continue
        try:
            value = values[0].decode("utf-8").strip()
        except UnicodeDecodeError:
            value = ""
        result[field] = value if _ID_PATTERN.fullmatch(value) else None
    return result


def _metadata_diagnostic(metadata: dict[str, str | None]) -> dict[str, bool]:
    """Expose receipt state without exposing IDs or message content."""
    return {f"{key}_present": bool(value) for key, value in metadata.items()}


def _meili_filter_user(user: str) -> str:
    escaped = user.replace("\\", "\\\\").replace('"', '\\"')
    return f'user = "{escaped}"'


def _limit(server: "MeilisearchMCPServer", value: Any) -> int:
    if value is None:
        return server.default_limit
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or not 1 <= value <= server.max_limit
    ):
        raise ValueError(f"limit must be an integer between 1 and {server.max_limit}")
    return value


def _env_bool(name: str, default: bool = False) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _parse_admins() -> frozenset[str]:
    """Parse the admin allowlist once, without substring matching."""
    return frozenset(
        value.strip()
        for value in os.getenv(
            "MEILI_MCP_ADMINS", os.getenv("MEILISEARCH_MCP_ADMINS", "")
        ).split(",")
        if value.strip()
    )


def json_serializer(obj: Any) -> str:
    """Custom JSON serializer for objects not serializable by default json code"""
    if isinstance(obj, datetime):
        return obj.isoformat()
    # Handle Meilisearch model objects by using their __dict__ if available
    if hasattr(obj, "__dict__"):
        return obj.__dict__
    return str(obj)


def create_server(
    url: str = "http://localhost:7700", api_key: Optional[str] = None
) -> "MeilisearchMCPServer":
    """Create and return a configured MeilisearchMCPServer instance."""
    return MeilisearchMCPServer(url, api_key)


def _configured_api_key() -> str:
    """Return a restricted service key; never accept or fall back to master."""
    api_key = os.getenv("MEILI_MCP_KEY") or os.getenv("MEILI_API_KEY")
    master_key = os.getenv("MEILI_MASTER_KEY")
    if not api_key:
        raise RuntimeError("MEILI_MCP_KEY is required; master keys are not accepted")
    if master_key and api_key == master_key:
        raise RuntimeError("MEILI_MCP_KEY must be distinct from MEILI_MASTER_KEY")
    return api_key


class MeilisearchMCPServer:
    def __init__(
        self,
        url: str = "http://localhost:7700",
        api_key: Optional[str] = None,
        log_dir: Optional[str] = None,
    ):
        """Initialize MCP server for Meilisearch"""
        # Set up logging directory
        if not log_dir:
            log_dir = os.getenv(
                "MEILI_MCP_LOG_DIR", os.path.expanduser("~/.librechat-search-mcp/logs")
            )

        self.logger = MCPLogger("librechat-search-mcp", log_dir)
        self.url = url
        self.api_key = api_key
        self.default_limit = _bounded_env_int(
            "MEILI_MCP_DEFAULT_LIMIT", DEFAULT_LIMIT, 1, MAX_LIMIT
        )
        self.max_limit = _bounded_env_int("MEILI_MCP_MAX_LIMIT", MAX_LIMIT, 1, 100)
        if self.default_limit > self.max_limit:
            self.default_limit = self.max_limit
        self.messages_index = os.getenv(
            "MEILI_MCP_MESSAGES_INDEX", os.getenv("MEILI_MESSAGES_INDEX", "messages")
        )
        self.conversations_index = os.getenv(
            "MEILI_MCP_CONVOS_INDEX", os.getenv("MEILI_CONVOS_INDEX", "convos")
        )
        # Authorization configuration is intentionally startup-scoped and never
        # supplied by a model argument.
        self.admins = _parse_admins()
        self.admin_scope_all_users = _env_bool(
            "MEILI_MCP_ADMIN_SCOPE_ALL_USERS"
        ) or _env_bool("MEILISEARCH_MCP_ADMIN_SCOPE_ALL_USERS")
        self.meili_client = MeilisearchClient(url, api_key)
        self.server = Server("chat-search")
        self._setup_handlers()

    def update_connection(
        self, url: Optional[str] = None, api_key: Optional[str] = None
    ):
        """Update connection settings and reinitialize client if needed"""
        if url:
            self.url = url
        if api_key:
            self.api_key = api_key

        self.meili_client = MeilisearchClient(self.url, self.api_key)
        self.logger.info("Updated Meilisearch connection settings", url=self.url)

    def _admin_user(self) -> str:
        caller = _require_user()
        if caller not in self.admins:
            raise PermissionError("Unauthorized admin search")
        return caller

    def _search_messages(
        self, arguments: Dict[str, Any], *, admin: bool = False
    ) -> list[Dict[str, Any]]:
        caller = self._admin_user() if admin else _require_user()
        query = arguments.get("query")
        conversation_id = arguments.get("conversationId")
        sender = arguments.get("sender")
        include_current = arguments.get("include_current_convo", False)
        if not isinstance(include_current, bool):
            raise ValueError("include_current_convo must be a boolean")
        metadata = _current_request_metadata.get()
        current_conversation = metadata.get("conversation_id")
        parent_message = metadata.get("parent_message_id")
        # Supplying the current conversation ID is an explicit opt-in even when
        # include_current_convo is omitted. This is useful for callers that can
        # identify the conversation but cannot propagate the request headers.
        explicit_current = bool(
            conversation_id
            and current_conversation
            and conversation_id == current_conversation
        )
        include_current = include_current or explicit_current
        if include_current and not parent_message and not explicit_current:
            raise ValueError(
                "Parent message metadata is required when include_current_convo is true"
            )
        target = arguments.get("user") if admin else caller
        if query is not None and not isinstance(query, str):
            raise ValueError("query must be a string")
        if conversation_id is not None and not isinstance(conversation_id, str):
            raise ValueError("conversationId must be a string")
        if sender is not None and not isinstance(sender, str):
            raise ValueError("sender must be a string")
        if target is not None and (
            not isinstance(target, str) or not USER_ID_PATTERN.fullmatch(target.strip())
        ):
            raise ValueError("user must be a non-empty, well-formed string")
        if admin and target is None and not self.admin_scope_all_users:
            raise ValueError("Admin searches require a target user")
        if (query is None or not query.strip()) and not (
            conversation_id and conversation_id.strip()
        ):
            raise ValueError("Provide a non-empty query or conversationId")
        requested = _limit(self, arguments.get("limit"))
        # Post-filtering needs bounded overfetch, but never exceeds the configured
        # hard maximum. The original hit order is preserved.
        search_limit = min(max(requested * 5, 20), self.max_limit)
        params: Dict[str, Any] = {"limit": search_limit}
        if target:
            params["filter"] = _meili_filter_user(target.strip())
        search_query = (
            query.strip()
            if isinstance(query, str) and query.strip()
            else conversation_id.strip()
        )
        result = self.meili_client.client.index(self.messages_index).search(
            search_query, params
        )
        allowed: list[Dict[str, Any]] = []
        for hit in result.get("hits", []):
            # Keep the authorization boundary in this process as well as in the
            # Meilisearch filter. This prevents an incorrectly configured index,
            # stale filter settings, or a surprising backend response from
            # widening a caller's scope.
            if target and hit.get("user") != target.strip():
                continue
            if not hit.get("text") or (
                conversation_id and hit.get("conversationId") != conversation_id
            ):
                continue
            # By default, suppress every message from the conversation that
            # produced this request. An explicit conversationId matching the
            # current conversation is an opt-in to return that conversation.
            if (
                not include_current
                and current_conversation
                and hit.get("conversationId") == current_conversation
            ):
                continue
            if (
                include_current
                and parent_message
                and hit.get("messageId") == parent_message
            ):
                continue
            hit_sender = hit.get("sender")
            if sender:
                wanted = "User" if sender.lower() == "user" else None
                if sender.lower() == "assistant":
                    if hit_sender == "User":
                        continue
                elif wanted and hit_sender != wanted:
                    continue
                elif wanted is None and hit_sender != sender:
                    continue
            fields = ["messageId", "conversationId", "sender", "text"]
            if admin:
                fields = ["user", *fields]
            item = {
                key: hit[key] for key in fields if key in hit and hit[key] is not None
            }
            if item.get("text"):
                allowed.append(item)
            if len(allowed) >= requested:
                break
        self.logger.info(
            "Search telemetry",
            tool="admin_search_messages" if admin else "search_messages",
            caller=caller,
            result_count=len(allowed),
            limit=requested,
        )
        return allowed

    def _search_conversations(
        self, arguments: Dict[str, Any], *, admin: bool = False
    ) -> list[Dict[str, Any]]:
        caller = self._admin_user() if admin else _require_user()
        query = arguments.get("query")
        target = arguments.get("user") if admin else caller
        if not isinstance(query, str) or not query.strip():
            raise ValueError("query must be a non-empty string")
        if target is not None and (
            not isinstance(target, str) or not USER_ID_PATTERN.fullmatch(target.strip())
        ):
            raise ValueError("user must be a non-empty, well-formed string")
        if admin and target is None and not self.admin_scope_all_users:
            raise ValueError("Admin searches require a target user")
        requested = _limit(self, arguments.get("limit"))
        params: Dict[str, Any] = {"limit": requested}
        if target:
            params["filter"] = _meili_filter_user(target.strip())
        result = self.meili_client.client.index(self.conversations_index).search(
            query.strip(), params
        )
        fields = ["conversationId", "title", "tags"]
        if admin:
            fields = ["user", *fields]
        output = [
            {key: hit[key] for key in fields if key in hit and hit[key] is not None}
            for hit in result.get("hits", [])
            if hit.get("title") and (not target or hit.get("user") == target.strip())
        ]
        self.logger.info(
            "Search telemetry",
            tool="admin_search_conversations" if admin else "search_conversations",
            caller=caller,
            result_count=len(output),
            limit=requested,
        )
        return output

    def _search_tools(self) -> list[types.Tool]:
        """Describe the deliberately small, read-only MCP surface."""
        limit = {
            "type": "integer",
            "minimum": 1,
            "maximum": MAX_LIMIT,
            "description": f"Maximum results to return (1-{MAX_LIMIT}); defaults to the server setting.",
        }
        message_schema = {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Terms or phrases to find in indexed messages. Long texts will produce poor/unrelated hits.",
                },
                "conversationId": {
                    "type": "string",
                    "description": "Optional known conversation ID to narrow message results.",
                },
                "sender": {
                    "type": "string",
                    "description": "Optional sender category or literal sender value.",
                },
                "include_current_convo": {
                    "type": "boolean",
                    "default": False,
                    "description": "Include the current conversation when true; the initiating parent message is always excluded.",
                },
                "limit": limit,
            },
            "additionalProperties": False,
        }
        admin_message_schema = {
            "type": "object",
            "properties": {
                "user": {
                    "type": "string",
                    "description": "User whose indexed messages are in scope.",
                },
                **message_schema["properties"],
            },
            "additionalProperties": False,
        }
        conversation_schema = {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Terms or phrases to find in conversation titles (title only; lack of hits here does not imply lack of related messages). Long texts will produce poor/unrelated hits.",
                },
                "limit": limit,
            },
            "required": ["query"],
            "additionalProperties": False,
        }
        admin_conversation_schema = {
            "type": "object",
            "properties": {
                "user": {
                    "type": "string",
                    "description": "User whose indexed conversations are in scope.",
                },
                **conversation_schema["properties"],
            },
            "required": ["query"],
            "additionalProperties": False,
        }
        return [
            types.Tool(
                name="search_messages",
                description="Search the caller's indexed message history for relevant context. Use proactively for continuity when prior discussions, decisions, files, or unresolved issues matter. Do not query long phrases or full message text, as this is a keyword search service. Optional conversationId, sender, and limit narrow the read-only result; results contain only messageId, conversationId, sender, and text.",
                inputSchema=message_schema,
            ),
            types.Tool(
                name="search_conversations",
                description="Find the caller's indexed conversations by title (does not search within messages). Do not query long phrases or full message text, as this is a keyword search service. Use proactively when an earlier thread is not known; pass a returned conversationId to search_messages. This read-only tool returns conversationId, title, and tags.",
                inputSchema=conversation_schema,
            ),
            types.Tool(
                name="admin_search_messages",
                description="Search indexed messages for a specified user for an explicitly requested administrative or support lookup. The caller must be authorized and normally supplies a target user. Do not query long phrases or full message text, as this is a keyword search service. Results contain user, messageId, conversationId, sender, and text. If authorization fails, stop without retrying or probing; the current server reports a generic search failure, and future policy may refuse unauthorized follow-ups.",
                inputSchema=admin_message_schema,
            ),
            types.Tool(
                name="admin_search_conversations",
                description="Find indexed conversations by title (does not search within messages) for a specified user for an explicitly requested administrative or support lookup. The caller must be authorized and normally supplies a target user. Do not query long phrases or full message text, as this is a keyword search service. Results contain user, conversationId, title, and tags. If authorization fails, stop without retrying or probing; the current server reports a generic search failure, and future policy may refuse unauthorized follow-ups.",
                inputSchema=admin_conversation_schema,
            ),
            types.Tool(
                name="health-check",
                description="Check whether the configured Meilisearch service is available. Read-only; returns a simple available or unavailable status and uses the configured restricted key.",
                inputSchema={
                    "type": "object",
                    "properties": {},
                    "additionalProperties": False,
                },
            ),
            types.Tool(
                name="get-version",
                description="Read the configured Meilisearch server version for compatibility or diagnostics. Read-only; returns version information and requires the configured key's permission.",
                inputSchema={
                    "type": "object",
                    "properties": {},
                    "additionalProperties": False,
                },
            ),
            types.Tool(
                name="get-stats",
                description="Read database-wide Meilisearch statistics for operational diagnostics. Read-only; returns the service's statistics and requires the configured key's permission.",
                inputSchema={
                    "type": "object",
                    "properties": {},
                    "additionalProperties": False,
                },
            ),
            types.Tool(
                name="get-health-status",
                description="Read structured Meilisearch health and index status for operational diagnostics. Read-only; returns the current health-status report and requires the configured key's permission.",
                inputSchema={
                    "type": "object",
                    "properties": {},
                    "additionalProperties": False,
                },
            ),
            types.Tool(
                name="get-system-info",
                description="Read Meilisearch system information for operational diagnostics. Read-only; returns the service's system-information report and requires the configured key's permission.",
                inputSchema={
                    "type": "object",
                    "properties": {},
                    "additionalProperties": False,
                },
            ),
            types.Tool(
                name="get-index-metrics",
                description="Read metrics for one configured Meilisearch index for operational diagnostics. Provide a known index UID; the read-only result contains that index's observed metrics and requires the configured key's permission.",
                inputSchema={
                    "type": "object",
                    "properties": {
                        "indexUid": {
                            "type": "string",
                            "description": "Known index UID whose metrics should be read.",
                        }
                    },
                    "required": ["indexUid"],
                    "additionalProperties": False,
                },
            ),
        ]

    def _setup_handlers(self):
        """Setup MCP request handlers"""

        @self.server.list_tools()
        async def handle_list_tools() -> list[types.Tool]:
            """List available tools"""
            return self._search_tools()
            if False:
                return [
                    types.Tool(
                        name="get-connection-settings",
                        description="Get current Meilisearch connection settings",
                        inputSchema={
                            "type": "object",
                            "properties": {},
                            "additionalProperties": False,
                        },
                    ),
                    types.Tool(
                        name="update-connection-settings",
                        description="Update Meilisearch connection settings",
                        inputSchema={
                            "type": "object",
                            "properties": {
                                "url": {"type": "string"},
                                "api_key": {"type": "string"},
                            },
                            "additionalProperties": False,
                        },
                    ),
                    types.Tool(
                        name="health-check",
                        description="Check Meilisearch server health",
                        inputSchema={
                            "type": "object",
                            "properties": {},
                            "additionalProperties": False,
                        },
                    ),
                    types.Tool(
                        name="get-version",
                        description="Get Meilisearch version information",
                        inputSchema={
                            "type": "object",
                            "properties": {},
                            "additionalProperties": False,
                        },
                    ),
                    types.Tool(
                        name="get-stats",
                        description="Get database statistics",
                        inputSchema={
                            "type": "object",
                            "properties": {},
                            "additionalProperties": False,
                        },
                    ),
                    types.Tool(
                        name="create-index",
                        description="Create a new Meilisearch index",
                        inputSchema={
                            "type": "object",
                            "properties": {
                                "uid": {"type": "string"},
                                "primaryKey": {"type": "string"},
                            },
                            "required": ["uid"],
                            "additionalProperties": False,
                        },
                    ),
                    types.Tool(
                        name="list-indexes",
                        description="List all Meilisearch indexes",
                        inputSchema={
                            "type": "object",
                            "properties": {},
                            "additionalProperties": False,
                        },
                    ),
                    types.Tool(
                        name="delete-index",
                        description="Delete a Meilisearch index",
                        inputSchema={
                            "type": "object",
                            "properties": {"uid": {"type": "string"}},
                            "required": ["uid"],
                            "additionalProperties": False,
                        },
                    ),
                    types.Tool(
                        name="get-documents",
                        description="Get documents from an index",
                        inputSchema={
                            "type": "object",
                            "properties": {
                                "indexUid": {"type": "string"},
                                "offset": {"type": "integer"},
                                "limit": {"type": "integer"},
                            },
                            "required": ["indexUid"],
                            "additionalProperties": False,
                        },
                    ),
                    types.Tool(
                        name="add-documents",
                        description="Add documents to an index",
                        inputSchema={
                            "type": "object",
                            "properties": {
                                "indexUid": {"type": "string"},
                                "documents": {
                                    "type": "array",
                                    "items": {
                                        "type": "object",
                                        "additionalProperties": True,
                                    },
                                },
                                "primaryKey": {"type": "string"},
                            },
                            "required": ["indexUid", "documents"],
                            "additionalProperties": False,
                        },
                    ),
                    types.Tool(
                        name="get-settings",
                        description="Get current settings for an index",
                        inputSchema={
                            "type": "object",
                            "properties": {"indexUid": {"type": "string"}},
                            "required": ["indexUid"],
                            "additionalProperties": False,
                        },
                    ),
                    types.Tool(
                        name="update-settings",
                        description="Update settings for an index",
                        inputSchema={
                            "type": "object",
                            "properties": {
                                "indexUid": {"type": "string"},
                                "settings": {
                                    "type": "object",
                                    "additionalProperties": True,
                                },
                            },
                            "required": ["indexUid", "settings"],
                            "additionalProperties": False,
                        },
                    ),
                    types.Tool(
                        name="search",
                        description="Search through Meilisearch indices. If indexUid is not provided, it will search across all indices.",
                        inputSchema={
                            "type": "object",
                            "properties": {
                                "query": {"type": "string"},
                                "indexUid": {"type": "string"},
                                "limit": {"type": "integer"},
                                "offset": {"type": "integer"},
                                "filter": {"type": "string"},
                                "sort": {
                                    "type": "array",
                                    "items": {"type": "string"},
                                },
                                "hybrid": {
                                    "type": "object",
                                    "properties": {
                                        "embedder": {
                                            "type": "string",
                                            "default": "default",
                                        },
                                        "semanticRatio": {"type": "number"},
                                    },
                                },
                            },
                            "required": ["query"],
                            "additionalProperties": False,
                        },
                    ),
                    types.Tool(
                        name="get-task",
                        description="Get information about a specific task",
                        inputSchema={
                            "type": "object",
                            "properties": {"taskUid": {"type": "integer"}},
                            "required": ["taskUid"],
                            "additionalProperties": False,
                        },
                    ),
                    types.Tool(
                        name="get-tasks",
                        description="Get list of tasks with optional filters",
                        inputSchema={
                            "type": "object",
                            "properties": {
                                "limit": {"type": "integer"},
                                "from": {"type": "integer"},
                                "reverse": {"type": "boolean"},
                                "batchUids": {
                                    "type": "array",
                                    "items": {"type": "string"},
                                },
                                "uids": {
                                    "type": "array",
                                    "items": {"type": "integer"},
                                },
                                "canceledBy": {
                                    "type": "array",
                                    "items": {"type": "string"},
                                },
                                "types": {
                                    "type": "array",
                                    "items": {"type": "string"},
                                },
                                "statuses": {
                                    "type": "array",
                                    "items": {"type": "string"},
                                },
                                "indexUids": {
                                    "type": "array",
                                    "items": {"type": "string"},
                                },
                                "afterEnqueuedAt": {"type": "string"},
                                "beforeEnqueuedAt": {"type": "string"},
                                "afterStartedAt": {"type": "string"},
                                "beforeStartedAt": {"type": "string"},
                                "afterFinishedAt": {"type": "string"},
                                "beforeFinishedAt": {"type": "string"},
                            },
                            "additionalProperties": False,
                        },
                    ),
                    types.Tool(
                        name="cancel-tasks",
                        description="Cancel tasks based on filters",
                        inputSchema={
                            "type": "object",
                            "properties": {
                                "uids": {"type": "string"},
                                "indexUids": {"type": "string"},
                                "types": {"type": "string"},
                                "statuses": {"type": "string"},
                            },
                            "additionalProperties": False,
                        },
                    ),
                    types.Tool(
                        name="get-keys",
                        description="Get list of API keys",
                        inputSchema={
                            "type": "object",
                            "properties": {
                                "offset": {"type": "integer"},
                                "limit": {"type": "integer"},
                            },
                            "additionalProperties": False,
                        },
                    ),
                    types.Tool(
                        name="create-key",
                        description="Create a new API key",
                        inputSchema={
                            "type": "object",
                            "properties": {
                                "description": {"type": "string"},
                                "actions": {
                                    "type": "array",
                                    "items": {"type": "string"},
                                },
                                "indexes": {
                                    "type": "array",
                                    "items": {"type": "string"},
                                },
                                "expiresAt": {"type": "string"},
                            },
                            "required": ["actions", "indexes"],
                            "additionalProperties": False,
                        },
                    ),
                    types.Tool(
                        name="delete-key",
                        description="Delete an API key",
                        inputSchema={
                            "type": "object",
                            "properties": {"key": {"type": "string"}},
                            "required": ["key"],
                            "additionalProperties": False,
                        },
                    ),
                    types.Tool(
                        name="get-health-status",
                        description="Get comprehensive health status of Meilisearch",
                        inputSchema={
                            "type": "object",
                            "properties": {},
                            "additionalProperties": False,
                        },
                    ),
                    types.Tool(
                        name="get-index-metrics",
                        description="Get detailed metrics for an index",
                        inputSchema={
                            "type": "object",
                            "properties": {"indexUid": {"type": "string"}},
                            "required": ["indexUid"],
                            "additionalProperties": False,
                        },
                    ),
                    types.Tool(
                        name="get-system-info",
                        description="Get system-level information",
                        inputSchema={
                            "type": "object",
                            "properties": {},
                            "additionalProperties": False,
                        },
                    ),
                    types.Tool(
                        name="create-chat-completion",
                        description="Create a conversational chat completion using Meilisearch's chat feature",
                        inputSchema={
                            "type": "object",
                            "properties": {
                                "workspace_uid": {
                                    "type": "string",
                                    "description": "Unique identifier of the chat workspace",
                                },
                                "messages": {
                                    "type": "array",
                                    "items": {
                                        "type": "object",
                                        "properties": {
                                            "role": {
                                                "type": "string",
                                                "enum": ["user", "assistant", "system"],
                                            },
                                            "content": {"type": "string"},
                                        },
                                        "required": ["role", "content"],
                                    },
                                    "description": "List of message objects comprising the chat history",
                                },
                                "model": {
                                    "type": "string",
                                    "default": "gpt-3.5-turbo",
                                    "description": "The model to use for completion",
                                },
                                "stream": {
                                    "type": "boolean",
                                    "default": True,
                                    "description": "Whether to stream the response (currently must be true)",
                                },
                            },
                            "required": ["workspace_uid", "messages"],
                            "additionalProperties": False,
                        },
                    ),
                    types.Tool(
                        name="get-chat-workspaces",
                        description="Get list of available chat workspaces",
                        inputSchema={
                            "type": "object",
                            "properties": {
                                "offset": {
                                    "type": "integer",
                                    "description": "Number of workspaces to skip",
                                },
                                "limit": {
                                    "type": "integer",
                                    "description": "Maximum number of workspaces to return",
                                },
                            },
                            "additionalProperties": False,
                        },
                    ),
                    types.Tool(
                        name="get-chat-workspace-settings",
                        description="Get settings for a specific chat workspace",
                        inputSchema={
                            "type": "object",
                            "properties": {
                                "workspace_uid": {
                                    "type": "string",
                                    "description": "Unique identifier of the chat workspace",
                                },
                            },
                            "required": ["workspace_uid"],
                            "additionalProperties": False,
                        },
                    ),
                    types.Tool(
                        name="update-chat-workspace-settings",
                        description="Update settings for a specific chat workspace",
                        inputSchema={
                            "type": "object",
                            "properties": {
                                "workspace_uid": {
                                    "type": "string",
                                    "description": "Unique identifier of the chat workspace",
                                },
                                "settings": {
                                    "type": "object",
                                    "description": "Settings to update for the workspace",
                                    "additionalProperties": True,
                                },
                            },
                            "required": ["workspace_uid", "settings"],
                            "additionalProperties": False,
                        },
                    ),
                ]

        @self.server.call_tool()
        async def handle_call_tool(
            name: str, arguments: Optional[Dict[str, Any]] = None
        ) -> list[types.TextContent]:
            """Handle tool execution"""
            try:
                allowed_tools = {
                    "search_messages",
                    "search_conversations",
                    "admin_search_messages",
                    "admin_search_conversations",
                    "health-check",
                    "get-version",
                    "get-stats",
                    "get-health-status",
                    "get-index-metrics",
                    "get-system-info",
                }
                if name not in allowed_tools:
                    raise ValueError("Unknown tool")
                if name == "search_messages":
                    result = self._search_messages(arguments or {})
                    return [types.TextContent(type="text", text=json.dumps(result))]
                elif name == "search_conversations":
                    result = self._search_conversations(arguments or {})
                    return [types.TextContent(type="text", text=json.dumps(result))]
                elif name == "admin_search_messages":
                    result = self._search_messages(arguments or {}, admin=True)
                    return [types.TextContent(type="text", text=json.dumps(result))]
                elif name == "admin_search_conversations":
                    result = self._search_conversations(arguments or {}, admin=True)
                    return [types.TextContent(type="text", text=json.dumps(result))]
                elif name == "update-connection-settings":
                    self.update_connection(
                        arguments.get("url"), arguments.get("api_key")
                    )
                    return [
                        types.TextContent(
                            type="text",
                            text=f"Successfully updated connection settings to URL: {self.url}",
                        )
                    ]

                elif name == "create-index":
                    result = self.meili_client.indexes.create_index(
                        arguments["uid"], arguments.get("primaryKey")
                    )
                    return [
                        types.TextContent(type="text", text=f"Created index: {result}")
                    ]

                elif name == "list-indexes":
                    indexes = self.meili_client.get_indexes()
                    formatted_json = json.dumps(
                        indexes, indent=2, default=json_serializer
                    )
                    return [
                        types.TextContent(
                            type="text", text=f"Indexes:\n{formatted_json}"
                        )
                    ]

                elif name == "delete-index":
                    result = self.meili_client.indexes.delete_index(arguments["uid"])
                    return [
                        types.TextContent(
                            type="text",
                            text=f"Successfully deleted index: {arguments['uid']}",
                        )
                    ]

                elif name == "get-documents":
                    # Use default values to fix None parameter issues (related to issue #17)
                    offset = arguments.get("offset", 0)
                    limit = arguments.get("limit", 20)
                    documents = self.meili_client.documents.get_documents(
                        arguments["indexUid"],
                        offset,
                        limit,
                    )
                    # Convert DocumentsResults object to proper JSON format (fixes issue #16)
                    formatted_json = json.dumps(
                        documents, indent=2, default=json_serializer
                    )
                    return [
                        types.TextContent(
                            type="text", text=f"Documents:\n{formatted_json}"
                        )
                    ]

                elif name == "add-documents":
                    result = self.meili_client.documents.add_documents(
                        arguments["indexUid"],
                        arguments["documents"],
                        arguments.get("primaryKey"),
                    )
                    return [
                        types.TextContent(
                            type="text", text=f"Added documents: {result}"
                        )
                    ]

                elif name == "health-check":
                    is_healthy = self.meili_client.health_check()
                    return [
                        types.TextContent(
                            type="text",
                            text=f"Meilisearch is {is_healthy and 'available' or 'unavailable'}",
                        )
                    ]

                elif name == "get-version":
                    version = self.meili_client.get_version()
                    return [
                        types.TextContent(type="text", text=f"Version info: {version}")
                    ]

                elif name == "get-stats":
                    stats = self.meili_client.get_stats()
                    return [
                        types.TextContent(type="text", text=f"Database stats: {stats}")
                    ]

                elif name == "get-settings":
                    settings = self.meili_client.settings.get_settings(
                        arguments["indexUid"]
                    )
                    return [
                        types.TextContent(
                            type="text", text=f"Current settings: {settings}"
                        )
                    ]

                elif name == "update-settings":
                    result = self.meili_client.settings.update_settings(
                        arguments["indexUid"], arguments["settings"]
                    )
                    return [
                        types.TextContent(
                            type="text", text=f"Settings updated: {result}"
                        )
                    ]

                elif name == "search":
                    search_results = self.meili_client.search(
                        query=arguments["query"],
                        index_uid=arguments.get("indexUid"),
                        limit=arguments.get("limit"),
                        offset=arguments.get("offset"),
                        filter=arguments.get("filter"),
                        sort=arguments.get("sort"),
                        hybrid=arguments.get("hybrid"),
                    )

                    # Format the results for better readability
                    formatted_results = json.dumps(
                        search_results, indent=2, default=json_serializer
                    )
                    return [
                        types.TextContent(
                            type="text",
                            text=f"Search results for '{arguments['query']}':\n{formatted_results}",
                        )
                    ]

                elif name == "get-task":
                    task = self.meili_client.tasks.get_task(arguments["taskUid"])
                    return [
                        types.TextContent(type="text", text=f"Task information: {task}")
                    ]

                elif name == "get-tasks":
                    # Filter out any invalid parameters
                    valid_params = {
                        "limit",
                        "from",
                        "reverse",
                        "batchUids",
                        "uids",
                        "canceledBy",
                        "types",
                        "statuses",
                        "indexUids",
                        "afterEnqueuedAt",
                        "beforeEnqueuedAt",
                        "afterStartedAt",
                        "beforeStartedAt",
                        "afterFinishedAt",
                        "beforeFinishedAt",
                    }
                    filtered_args = (
                        {k: v for k, v in arguments.items() if k in valid_params}
                        if arguments
                        else {}
                    )
                    tasks = self.meili_client.tasks.get_tasks(filtered_args)
                    return [types.TextContent(type="text", text=f"Tasks: {tasks}")]

                elif name == "cancel-tasks":
                    result = self.meili_client.tasks.cancel_tasks(arguments)
                    return [
                        types.TextContent(
                            type="text", text=f"Tasks cancelled: {result}"
                        )
                    ]

                elif name == "get-keys":
                    keys = self.meili_client.keys.get_keys(arguments)
                    return [types.TextContent(type="text", text=f"API keys: {keys}")]

                elif name == "create-key":
                    key = self.meili_client.keys.create_key(
                        {
                            "description": arguments.get("description"),
                            "actions": arguments["actions"],
                            "indexes": arguments["indexes"],
                            "expiresAt": arguments.get("expiresAt"),
                        }
                    )
                    return [
                        types.TextContent(type="text", text=f"Created API key: {key}")
                    ]

                elif name == "delete-key":
                    self.meili_client.keys.delete_key(arguments["key"])
                    return [
                        types.TextContent(
                            type="text",
                            text=f"Successfully deleted API key: {arguments['key']}",
                        )
                    ]

                elif name == "get-health-status":
                    status = self.meili_client.monitoring.get_health_status()
                    self.logger.info("Health status checked", status=status.__dict__)
                    return [
                        types.TextContent(
                            type="text",
                            text=f"Health status: {json.dumps(status.__dict__, default=json_serializer)}",
                        )
                    ]

                elif name == "get-index-metrics":
                    metrics = self.meili_client.monitoring.get_index_metrics(
                        arguments["indexUid"]
                    )
                    self.logger.info(
                        "Index metrics retrieved",
                        index=arguments["indexUid"],
                        metrics=metrics.__dict__,
                    )
                    return [
                        types.TextContent(
                            type="text",
                            text=f"Index metrics: {json.dumps(metrics.__dict__, default=json_serializer)}",
                        )
                    ]

                elif name == "get-system-info":
                    info = self.meili_client.monitoring.get_system_information()
                    self.logger.info("System information retrieved", info=info)
                    return [
                        types.TextContent(
                            type="text", text=f"System information: {info}"
                        )
                    ]

                elif name == "create-chat-completion":
                    response = await self.chat_manager.create_chat_completion(
                        workspace_uid=arguments["workspace_uid"],
                        messages=arguments["messages"],
                        model=arguments.get("model", "gpt-3.5-turbo"),
                        stream=arguments.get("stream", True),
                    )
                    return [
                        types.TextContent(
                            type="text",
                            text=f"Chat completion response:\n{response}",
                        )
                    ]

                elif name == "get-chat-workspaces":
                    workspaces = await self.chat_manager.get_chat_workspaces(
                        offset=arguments.get("offset") if arguments else None,
                        limit=arguments.get("limit") if arguments else None,
                    )
                    formatted_json = json.dumps(
                        workspaces, indent=2, default=json_serializer
                    )
                    return [
                        types.TextContent(
                            type="text",
                            text=f"Chat workspaces:\n{formatted_json}",
                        )
                    ]

                elif name == "get-chat-workspace-settings":
                    settings = await self.chat_manager.get_chat_workspace_settings(
                        workspace_uid=arguments["workspace_uid"]
                    )
                    formatted_json = json.dumps(
                        settings, indent=2, default=json_serializer
                    )
                    return [
                        types.TextContent(
                            type="text",
                            text=f"Workspace settings for '{arguments['workspace_uid']}':\n{formatted_json}",
                        )
                    ]

                elif name == "update-chat-workspace-settings":
                    updated_settings = (
                        await self.chat_manager.update_chat_workspace_settings(
                            workspace_uid=arguments["workspace_uid"],
                            settings=arguments["settings"],
                        )
                    )
                    formatted_json = json.dumps(
                        updated_settings, indent=2, default=json_serializer
                    )
                    return [
                        types.TextContent(
                            type="text",
                            text=f"Updated workspace settings for '{arguments['workspace_uid']}':\n{formatted_json}",
                        )
                    ]

                raise ValueError(f"Unknown tool: {name}")

            except Exception as e:
                # Do not put query text or arbitrary tool arguments in logs.
                self.logger.error(f"Error executing tool {name}", tool=name)
                if name in {
                    "search_messages",
                    "search_conversations",
                    "admin_search_messages",
                    "admin_search_conversations",
                }:
                    return [
                        types.TextContent(type="text", text="Search request failed")
                    ]
                return [types.TextContent(type="text", text=f"Error: {str(e)}")]

    async def run(self):
        """Run the MCP server"""
        logger.info("Starting Meilisearch MCP server...")

        async with mcp.server.stdio.stdio_server() as (read_stream, write_stream):
            await self.server.run(
                read_stream,
                write_stream,
                InitializationOptions(
                    server_name="chat-search",
                    server_version="0.1.0",
                    capabilities=self.server.get_capabilities(
                        notification_options=NotificationOptions(),
                        experimental_capabilities={},
                    ),
                ),
            )

    def cleanup(self):
        """Clean shutdown"""
        self.logger.info("Shutting down MCP server")
        self.logger.shutdown()


def create_http_app(server: MeilisearchMCPServer):
    """Create the native Streamable HTTP ASGI application."""
    from contextlib import asynccontextmanager
    from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
    from starlette.applications import Starlette
    from starlette.responses import JSONResponse
    from starlette.routing import Mount, Route

    manager = StreamableHTTPSessionManager(server.server, json_response=True)

    @asynccontextmanager
    async def lifespan(app):
        async with manager.run():
            yield

    async def health(request):
        return JSONResponse({"status": "ok"})

    class RequestIdentityMiddleware:
        def __init__(self, app):
            self.app = app

        async def __call__(self, scope, receive, send):
            token = _current_user.set(_request_user_id(scope))
            metadata = _request_metadata(scope)
            metadata_token = _current_request_metadata.set(metadata)
            # Presence-only diagnostics make header propagation observable without
            # putting IDs, prompts, or message content into logs.
            server.logger.info(
                "Request metadata received", **_metadata_diagnostic(metadata)
            )
            try:
                await self.app(scope, receive, send)
            finally:
                _current_request_metadata.reset(metadata_token)
                _current_user.reset(token)

    async def dispatch_mcp(scope, receive, send):
        """Handle both MCP spellings without Starlette's private-host redirect."""
        if scope.get("path") in {"/mcp", "/mcp/"}:
            await manager.handle_request(scope, receive, send)
            return
        response = JSONResponse({"detail": "Not found"}, status_code=404)
        await response(scope, receive, send)

    # Mounting at `/mcp` makes Starlette redirect `/mcp` to `/mcp/`.
    # LibreChat intentionally rejects that private-host redirect, so dispatch
    # both paths explicitly and never emit the redirect in the first place.
    application = Starlette(
        routes=[Route("/health", health), Mount("/", app=dispatch_mcp)],
        lifespan=lifespan,
    )
    return RequestIdentityMiddleware(application)


def main():
    """Main entry point for native Streamable HTTP transport."""
    url = os.getenv("MEILI_HOST", os.getenv("MEILI_HTTP_ADDR", "http://localhost:7700"))
    api_key = _configured_api_key()
    server = create_server(url, api_key)
    server.logger.info(
        "MCP server starting",
        transport=os.getenv("MEILI_MCP_TRANSPORT", "http").lower(),
        log_dir=os.getenv(
            "MEILI_MCP_LOG_DIR", os.path.expanduser("~/.librechat-search-mcp/logs")
        ),
    )
    if os.getenv("MEILI_MCP_TRANSPORT", "http").lower() == "stdio":
        asyncio.run(server.run())
        return
    import uvicorn

    uvicorn.run(
        create_http_app(server),
        host=os.getenv("MEILI_MCP_HOST", "0.0.0.0"),
        port=_bounded_env_int("MEILI_MCP_PORT", 8000, 1, 65535),
        log_level="info",
    )


if __name__ == "__main__":
    main()
