import pytest
from unittest.mock import MagicMock, patch

from src.meilisearch_mcp import server as module


@pytest.fixture
def server():
    fake = MagicMock()
    messages = MagicMock()
    convos = MagicMock()
    fake.client.index.side_effect = lambda name: (
        messages if name == "messages" else convos
    )
    with (patch.object(module, "MeilisearchClient", return_value=fake),):
        with patch.dict(
            module.os.environ,
            {
                "MEILISEARCH_MCP_ADMINS": " admin-a,admin-b ",
                "MEILISEARCH_MCP_ADMIN_SCOPE_ALL_USERS": "false",
            },
            clear=False,
        ):
            instance = module.create_server()
    instance.messages = messages
    instance.convos = convos
    return instance


def identity(value):
    return module._current_user.set(value)


def test_missing_or_malformed_identity_fails_closed(server):
    for value in (None, "", "bad\nuser", "bad\x00user"):
        token = identity(value)
        try:
            with pytest.raises(ValueError, match="User-Id"):
                server._search_messages({"query": "x"})
        finally:
            module._current_user.reset(token)


def test_normal_search_ignores_model_supplied_target_user(server):
    server.messages.search.return_value = {"hits": []}
    token = identity("user-a")
    try:
        server._search_messages({"query": "x", "user": "user-b"})
    finally:
        module._current_user.reset(token)
    params = server.messages.search.call_args.args[1]
    assert params["filter"] == 'user = "user-a"'


def test_admin_requires_exact_allowlisted_header(server):
    token = identity("not-admin")
    try:
        with pytest.raises(PermissionError):
            server._search_messages({"query": "x", "user": "target"}, admin=True)
    finally:
        module._current_user.reset(token)


def test_request_identity_rejects_duplicate_empty_and_invalid_headers():
    assert module._request_user_id({"headers": []}) is None
    assert module._request_user_id({"headers": [(b"user-id", b"")]}) is None
    assert (
        module._request_user_id(
            {"headers": [(b"User-Id", b"one"), (b"user-id", b"two")]}
        )
        is None
    )
    assert module._request_user_id({"headers": [(b"user-id", b"\xff")]}) is None
    assert module._request_user_id({"headers": [(b"user-id", b"user-a")]}) == "user-a"


def test_admin_target_user_is_filtered_and_redacted(server):
    server.messages.search.return_value = {
        "hits": [
            {
                "user": "target",
                "messageId": "m",
                "conversationId": "c",
                "sender": "User",
                "text": "hello",
                "secret": 1,
            }
        ]
    }
    token = identity("admin-a")
    try:
        result = server._search_messages(
            {"query": "hello", "user": "target"}, admin=True
        )
    finally:
        module._current_user.reset(token)
    assert result[0]["user"] == "target"
    assert "secret" not in result[0]
    params = server.messages.search.call_args.args[1]
    assert params["filter"] == 'user = "target"'
    assert params["limit"] == 20


def test_message_results_are_defense_in_depth_filtered_by_user(server):
    server.messages.search.return_value = {
        "hits": [
            {"user": "other-user", "text": "must not leak"},
            {"user": "user-a", "text": "allowed"},
        ]
    }
    token = identity("user-a")
    try:
        result = server._search_messages({"query": "hello", "limit": 2})
    finally:
        module._current_user.reset(token)
    assert result == [{"text": "allowed"}]


def test_conversation_results_are_defense_in_depth_filtered_by_user(server):
    server.convos.search.return_value = {
        "hits": [
            {"user": "other-user", "title": "must not leak"},
            {"user": "user-a", "title": "allowed"},
        ]
    }
    token = identity("user-a")
    try:
        result = server._search_conversations({"query": "hello", "limit": 2})
    finally:
        module._current_user.reset(token)
    assert result == [{"title": "allowed"}]


def test_admin_requires_target_unless_explicit_all_users(server):
    token = identity("admin-a")
    try:
        with pytest.raises(ValueError, match="target user"):
            server._search_messages({"query": "x"}, admin=True)
    finally:
        module._current_user.reset(token)


def test_conversation_and_sender_filters_apply_after_bounded_overfetch(server):
    server.messages.search.return_value = {
        "hits": [
            {
                "user": "user-a",
                "conversationId": "other",
                "sender": "User",
                "text": "x",
            },
            {
                "user": "user-a",
                "conversationId": "wanted",
                "sender": "model",
                "text": "y",
            },
            {
                "user": "user-a",
                "conversationId": "wanted",
                "sender": "User",
                "text": "z",
            },
        ]
    }
    token = identity("user-a")
    try:
        result = server._search_messages(
            {
                "query": "x",
                "conversationId": "wanted",
                "sender": "assistant",
                "limit": 1,
            }
        )
    finally:
        module._current_user.reset(token)
    assert result == [{"conversationId": "wanted", "sender": "model", "text": "y"}]
    assert server.messages.search.call_args.args[1]["limit"] == 20


def test_all_users_scope_has_no_user_filter_only_when_enabled(server):
    server.admin_scope_all_users = True
    server.messages.search.return_value = {"hits": []}
    token = identity("admin-a")
    try:
        server._search_messages({"query": "x"}, admin=True)
    finally:
        module._current_user.reset(token)
    assert "filter" not in server.messages.search.call_args.args[1]


def test_admin_target_rejects_control_characters(server):
    token = identity("admin-a")
    try:
        with pytest.raises(ValueError, match="well-formed"):
            server._search_messages(
                {"query": "x", "user": "target\nforged"}, admin=True
            )
    finally:
        module._current_user.reset(token)


def test_http_mcp_path_fails_closed_for_missing_or_ambiguous_identity(server):
    import asyncio
    import httpx
    from mcp.server.streamable_http_manager import StreamableHTTPSessionManager

    async def fake_handle(self, scope, receive, send):
        assert module._request_user_id(scope) is None
        assert module._current_user.get() is None
        with pytest.raises(ValueError, match="User-Id"):
            server._search_messages({"query": "secret"})
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"checked"})

    async def exercise():
        with patch.object(
            StreamableHTTPSessionManager, "handle_request", new=fake_handle
        ):
            app = module.create_http_app(server)
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as client:
                for headers in ({}, {"User-Id": "one, two"}):
                    response = await client.post("/mcp", content=b"{}", headers=headers)
                    assert response.status_code == 200
                    assert response.text == "checked"

    asyncio.run(exercise())


def test_tool_descriptions_cover_scope_inputs_outputs_and_authorization(server):
    tools = {tool.name: tool for tool in server._search_tools()}
    assert set(tools) == {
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
    assert all(len(tool.description) >= 100 for tool in tools.values())
    assert "proactively" in tools["search_messages"].description
    assert "authorization fails" in tools["admin_search_messages"].description
    assert "generic search failure" in tools["admin_search_conversations"].description
    assert tools["search_messages"].inputSchema["properties"]["query"]["description"]
    assert tools["get-index-metrics"].inputSchema["properties"]["indexUid"][
        "description"
    ]


def test_tool_discovery_contains_only_approved_m2_tools(server):
    names = {tool.name for tool in server._search_tools()}
    assert {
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
    } == names
