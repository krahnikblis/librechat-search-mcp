# MCP tool descriptions

This server exposes a deliberately small, read-only search and diagnostics surface. The descriptions below are the agent-facing contract: they explain when a tool is useful, what it accepts, what it returns, and the authorization boundary without exposing implementation mechanics.

## Historical search

### `search_messages`

Search the caller's indexed message history for relevant prior context. Use this proactively when an earlier discussion, decision, preference, person, file, or unresolved issue would improve continuity or avoid guessing. This is read-only and does not modify or persist memory.

Inputs:

- `query` (optional string): terms or phrases to search. A conversation-only lookup may use `conversationId` instead.
- `conversationId` (optional string): a conversation ID returned by a prior search; do not invent IDs.
- `sender` (optional string): `user`, `assistant`, or a literal sender value.
- `limit` (optional integer): maximum results, bounded by the server's configured limit.

The server applies the caller's search scope. Normal searches do not accept a target user or raw Meilisearch filter. Results are a bounded JSON list containing only `messageId`, `conversationId`, `sender`, and `text`. Sender and conversation narrowing is applied to the bounded retrieval, so fewer results than `limit` can be valid and original search order is retained.

### `search_conversations`

Find the caller's indexed conversations by title. Use this proactively when the relevant earlier thread is not known, then pass a returned `conversationId` to `search_messages`. This is read-only.

Inputs:

- `query` (required string): terms or phrases to search in conversation titles.
- `limit` (optional integer): maximum results, bounded by the server's configured limit.

The server applies the caller's search scope. Results are a bounded JSON list containing only `conversationId`, `title`, and `tags`; this tool does not search message bodies.

## Administrative search

Administrative tools are for an explicitly requested support or audit lookup, not ordinary continuity. The caller must be authorized by the service, and a target `user` is normally required. The first administrative lookup should be directly requested by the user; after a successful administrative result, related follow-up searches may be reasonable when clearly part of the same request.

If authorization fails, the agent should stop, avoid retries or probing, and explain that administrative access is unavailable. The current server intentionally returns the same generic `Search request failed` response for authorization, validation, and backend failures; a future refusal policy may make unauthorized follow-ups explicit, but this documentation does not claim that behavior is already implemented.

### `admin_search_messages`

Search indexed messages for one specified user.

Inputs:

- `user` (optional string): target user. Required unless the explicit all-user administrative scope setting is enabled; use only an identifier supplied for the audit, never a guessed or enumerated ID.
- `query` (optional string): terms or phrases to search.
- `conversationId` (optional string): known conversation ID to narrow the search.
- `sender` (optional string): `user`, `assistant`, or a literal sender value.
- `limit` (optional integer): maximum results, bounded by the server's configured limit.

The server checks administrative authorization and applies the target-user scope. Results contain only `user`, `messageId`, `conversationId`, `sender`, and `text`.

### `admin_search_conversations`

Find indexed conversations for one specified user by title.

Inputs:

- `user` (optional string): target user. Required unless the explicit all-user administrative scope setting is enabled.
- `query` (required string): terms or phrases to search in conversation titles.
- `limit` (optional integer): maximum results, bounded by the server's configured limit.

The server checks administrative authorization and applies the target-user scope. Results contain only `user`, `conversationId`, `title`, and `tags`.

## Operational diagnostics

These tools are read-only and use the configured restricted Meilisearch key. They are for availability, compatibility, and operator diagnostics—not for changing indexes, documents, settings, or keys. The key must have the permission required by the underlying Meilisearch endpoint; a search-only key may be insufficient.

| Tool | Inputs | Output and scope |
| --- | --- | --- |
| `health-check` | None | Simple available/unavailable status for the configured Meilisearch service. |
| `get-version` | None | Meilisearch version information. |
| `get-stats` | None | Database-wide Meilisearch statistics. |
| `get-health-status` | None | Structured health and index-status report. |
| `get-system-info` | None | Meilisearch system-information report. |
| `get-index-metrics` | Required `indexUid` for a known index | Metrics observed for that one index. |

Diagnostics do not expand search scope and do not return API keys or master-key material. Errors from these endpoints may reflect the permissions of the configured restricted key and should be reported as an operational limitation rather than worked around by requesting secrets.

## Scope summary

Only the four search tools and six read-only diagnostics above are discoverable. The inherited upstream administration, document mutation, settings mutation, task, key-management, chat, and connection-setting tools are not part of this server's exposed MCP surface.
