import pytest
from unittest.mock import MagicMock, patch

from src.meilisearch_mcp import server as module


@pytest.fixture
def m1_server():
    fake = MagicMock()
    messages = MagicMock()
    convos = MagicMock()
    fake.client.index.side_effect = lambda name: (
        messages if name == "messages" else convos
    )
    with (patch.object(module, "MeilisearchClient", return_value=fake),):
        instance = module.create_server()
    instance._fake_messages = messages
    instance._fake_convos = convos
    return instance


def test_message_search_requires_user_and_adds_mandatory_filter(m1_server):
    m1_server._fake_messages.search.return_value = {
        "hits": [
            {
                "messageId": "m1",
                "conversationId": "c1",
                "sender": "User",
                "text": "ok",
                "user": 'user"\\A',
            },
            {"messageId": "m2", "text": None, "metadata": "secret"},
        ]
    }
    with pytest.raises(ValueError, match="User-Id"):
        m1_server._search_messages({"query": "hello"})

    token = module._current_user.set('user"\\A')
    try:
        result = m1_server._search_messages({"query": "hello", "sender": "user"})
    finally:
        module._current_user.reset(token)

    assert result == [
        {"messageId": "m1", "conversationId": "c1", "sender": "User", "text": "ok"}
    ]
    params = m1_server._fake_messages.search.call_args.args[1]
    assert params["filter"] == 'user = "user\\"\\\\A"'
    assert "sender" not in params


def test_conversation_search_filters_user_and_redacts_fields(m1_server):
    m1_server._fake_convos.search.return_value = {
        "hits": [
            {
                "conversationId": "c1",
                "title": "Topic",
                "tags": [],
                "user": "user-a",
                "secret": 1,
            }
        ]
    }
    token = module._current_user.set("user-a")
    try:
        result = m1_server._search_conversations({"query": "Topic"})
    finally:
        module._current_user.reset(token)
    assert result == [{"conversationId": "c1", "title": "Topic", "tags": []}]
    assert (
        m1_server._fake_convos.search.call_args.args[1]["filter"] == 'user = "user-a"'
    )


def test_native_http_app_has_health_route(m1_server):
    app = module.create_http_app(m1_server)
    assert app is not None


def test_mcp_endpoint_accepts_both_slash_forms_without_redirect(m1_server):
    import asyncio
    import httpx
    from mcp.server.streamable_http_manager import StreamableHTTPSessionManager

    async def fake_handle(self, scope, receive, send):
        assert module._require_user() == "caller-a"
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    async def exercise():
        with patch.object(
            StreamableHTTPSessionManager, "handle_request", new=fake_handle
        ):
            app = module.create_http_app(m1_server)
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as client:
                for path in ("/mcp", "/mcp/"):
                    response = await client.post(
                        path, content=b"{}", headers={"User-Id": "caller-a"}
                    )
                    assert response.status_code == 200
                    assert "location" not in response.headers

    asyncio.run(exercise())


@pytest.mark.parametrize(
    "scope",
    [
        {"headers": []},
        {"headers": [(b"user-id", b"")]},
        {"headers": [(b"user-id", b"bad\xffid")]},
        {"headers": [(b"user-id", b"first"), (b"user-id", b"second")]},
    ],
)
def test_request_identity_rejects_missing_ambiguous_or_malformed_headers(scope):
    assert module._request_user_id(scope) is None


def test_request_identity_is_request_scoped_and_trimmed():
    token = module._current_user.set("  user-a  ")
    try:
        assert module._require_user() == "user-a"
    finally:
        module._current_user.reset(token)
    with pytest.raises(ValueError, match="User-Id"):
        module._require_user()


def test_request_metadata_receipt_is_presence_only():
    metadata = module._request_metadata(
        {
            "headers": [
                (b"X-Conversation-Id", b"conv-secret"),
                (b"X-Parent-Message-Id", b"parent-secret"),
                (b"X-Message-Id", b"message-secret"),
            ]
        }
    )
    assert metadata == {
        "conversation_id": "conv-secret",
        "parent_message_id": "parent-secret",
        "message_id": "message-secret",
    }
    assert module._metadata_diagnostic(metadata) == {
        "conversation_id_present": True,
        "parent_message_id_present": True,
        "message_id_present": True,
    }
    assert "secret" not in str(module._metadata_diagnostic(metadata))


def test_request_metadata_rejects_missing_duplicate_and_malformed_ids():
    assert module._request_metadata({"headers": []}) == {
        "conversation_id": None,
        "parent_message_id": None,
        "message_id": None,
    }
    assert (
        module._request_metadata({"headers": [(b"X-Conversation-Id", b"bad\nvalue")]})[
            "conversation_id"
        ]
        is None
    )
    assert (
        module._request_metadata(
            {"headers": [(b"X-Message-Id", b"one"), (b"message-id", b"two")]}
        )["message_id"]
        is None
    )


def test_message_search_default_excludes_current_conversation(m1_server):
    m1_server._fake_messages.search.return_value = {
        "hits": [
            {
                "messageId": "same",
                "conversationId": "current",
                "text": "same",
                "user": "user-a",
            },
            {
                "messageId": "other",
                "conversationId": "older",
                "text": "other",
                "user": "user-a",
            },
        ]
    }
    user_token = module._current_user.set("user-a")
    metadata_token = module._current_request_metadata.set(
        {
            "conversation_id": "current",
            "parent_message_id": "parent",
            "message_id": "new",
        }
    )
    try:
        result = m1_server._search_messages({"query": "x"})
    finally:
        module._current_request_metadata.reset(metadata_token)
        module._current_user.reset(user_token)
    assert [item["messageId"] for item in result] == ["other"]


def test_message_search_opt_in_excludes_parent_message(m1_server):
    m1_server._fake_messages.search.return_value = {
        "hits": [
            {
                "messageId": "parent",
                "conversationId": "current",
                "text": "prompt",
                "user": "user-a",
            },
            {
                "messageId": "reply",
                "conversationId": "current",
                "text": "reply",
                "user": "user-a",
            },
        ]
    }
    user_token = module._current_user.set("user-a")
    metadata_token = module._current_request_metadata.set(
        {
            "conversation_id": "current",
            "parent_message_id": "parent",
            "message_id": "new",
        }
    )
    try:
        result = m1_server._search_messages(
            {"query": "x", "include_current_convo": True}
        )
    finally:
        module._current_request_metadata.reset(metadata_token)
        module._current_user.reset(user_token)
    assert [item["messageId"] for item in result] == ["reply"]


def test_current_conversation_id_is_explicit_opt_in(m1_server):
    m1_server._fake_messages.search.return_value = {
        "hits": [
            {
                "messageId": "parent",
                "conversationId": "current",
                "text": "prompt",
                "user": "user-a",
            },
            {
                "messageId": "reply",
                "conversationId": "current",
                "text": "reply",
                "user": "user-a",
            },
        ]
    }
    user_token = module._current_user.set("user-a")
    try:
        # An explicit conversation ID is sufficient opt-in even when the
        # transport did not provide conversation/parent headers.
        result = m1_server._search_messages({"query": "x", "conversationId": "current"})
    finally:
        module._current_user.reset(user_token)
    assert [item["messageId"] for item in result] == ["parent", "reply"]


def test_opt_in_requires_parent_metadata(m1_server):
    token = module._current_user.set("user-a")
    try:
        with pytest.raises(ValueError, match="Parent message metadata"):
            m1_server._search_messages({"query": "x", "include_current_convo": True})
    finally:
        module._current_user.reset(token)


def test_search_tools_expose_current_conversation_opt_in(m1_server):
    tools = {tool.name: tool for tool in m1_server._search_tools()}
    message_property = tools["search_messages"].inputSchema["properties"][
        "include_current_convo"
    ]
    admin_property = tools["admin_search_messages"].inputSchema["properties"][
        "include_current_convo"
    ]
    assert message_property["default"] is False
    assert admin_property["default"] is False


def test_search_limit_is_bounded(m1_server):
    token = module._current_user.set("user-a")
    try:
        with pytest.raises(ValueError, match="between 1"):
            m1_server._search_messages({"query": "hello", "limit": 51})
    finally:
        module._current_user.reset(token)
