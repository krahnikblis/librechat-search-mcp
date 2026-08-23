import json

import pytest

from scripts import check_index_contract as diagnostics
from src.meilisearch_mcp import server


def test_diagnostics_reports_contract_without_writing_or_exposing_key(
    monkeypatch, capsys
):
    calls = []

    def fake_get(base, path, key, timeout=5.0):
        calls.append((path, key))
        if path == "/health":
            return 200, {"status": "available"}
        if path.endswith("/settings"):
            return 200, {
                "filterableAttributes": ["user", "conversationId"],
                "sortableAttributes": [],
            }
        return 200, {"primaryKey": "messageId"}

    monkeypatch.setenv("MEILI_API_KEY", "restricted-secret")
    monkeypatch.delenv("MEILI_MCP_KEY", raising=False)
    monkeypatch.delenv("MEILI_MASTER_KEY", raising=False)
    monkeypatch.setattr(diagnostics, "_get", fake_get)
    assert diagnostics.main() == 0
    output = capsys.readouterr().out
    result = json.loads(output)
    assert result["status"] == "pass"
    assert result["indexes"]["messages"]["primary_key"] == "messageId"
    assert result["indexes"]["messages"]["sortable_attributes"] == []
    assert all(key == "restricted-secret" for _, key in calls)
    assert "restricted-secret" not in output


def test_diagnostics_fails_clearly_for_missing_filterable_attribute(
    monkeypatch, capsys
):
    monkeypatch.setenv("MEILI_API_KEY", "restricted-secret")
    monkeypatch.delenv("MEILI_MCP_KEY", raising=False)
    monkeypatch.setattr(
        diagnostics,
        "_get",
        lambda base, path, key, timeout=5.0: (
            200,
            (
                {"status": "available"}
                if path == "/health"
                else (
                    {"primaryKey": "id"}
                    if not path.endswith("/settings")
                    else {"filterableAttributes": ["user"]}
                )
            ),
        ),
    )
    assert diagnostics.main() == 1
    result = json.loads(capsys.readouterr().out)
    assert any("conversationId" in error for error in result["errors"])


def test_diagnostics_refuses_master_key(monkeypatch, capsys):
    monkeypatch.delenv("MEILI_API_KEY", raising=False)
    monkeypatch.delenv("MEILI_MCP_KEY", raising=False)
    monkeypatch.setenv("MEILI_MASTER_KEY", "master-secret")
    assert diagnostics.main() == 1
    output = capsys.readouterr().out
    assert "MEILI_MCP_KEY is required" in output
    assert "master-secret" not in output


def test_server_never_falls_back_to_master_key(monkeypatch):
    monkeypatch.delenv("MEILI_API_KEY", raising=False)
    monkeypatch.setenv("MEILI_MASTER_KEY", "master-secret")
    with pytest.raises(RuntimeError, match="master keys are not accepted"):
        server._configured_api_key()


def test_server_uses_restricted_api_key(monkeypatch):
    monkeypatch.setenv("MEILI_API_KEY", "restricted-secret")
    monkeypatch.setenv("MEILI_MASTER_KEY", "master-secret")
    assert server._configured_api_key() == "restricted-secret"


def test_diagnostics_rejects_key_equal_to_master(monkeypatch, capsys):
    monkeypatch.setenv("MEILI_MCP_KEY", "same-secret")
    monkeypatch.setenv("MEILI_MASTER_KEY", "same-secret")
    assert diagnostics.main() == 1
    output = capsys.readouterr().out
    assert "distinct" in output
    assert "same-secret" not in output


def test_diagnostics_error_schema_and_endpoint_redaction(monkeypatch, capsys):
    monkeypatch.setenv("MEILI_MCP_KEY", "restricted-secret")
    monkeypatch.setenv(
        "MEILI_HOST", "https://user:password@example.test:7700/?token=url-secret"
    )
    monkeypatch.setattr(
        diagnostics,
        "_get",
        lambda *args, **kwargs: (_ for _ in ()).throw(TimeoutError()),
    )
    assert diagnostics.main() == 1
    result = json.loads(capsys.readouterr().out)
    assert set(result) == {
        "status",
        "endpoint",
        "authentication",
        "indexes",
        "readiness",
        "errors",
    }
    assert result["endpoint"] == "https://example.test:7700/"
    assert result["errors"] == ["Meilisearch health check failed: TimeoutError"]
    serialized = json.dumps(result)
    assert "password" not in serialized
    assert "url-secret" not in serialized
    assert "restricted-secret" not in serialized


def test_diagnostics_handles_malformed_endpoint_without_schema_break(
    monkeypatch, capsys
):
    monkeypatch.setenv("MEILI_MCP_KEY", "restricted-secret")
    monkeypatch.setenv("MEILI_HOST", "http://[malformed")
    monkeypatch.setattr(
        diagnostics,
        "_get",
        lambda *args, **kwargs: (_ for _ in ()).throw(TimeoutError()),
    )
    assert diagnostics.main() == 1
    result = json.loads(capsys.readouterr().out)
    assert set(result) == {
        "status",
        "endpoint",
        "authentication",
        "indexes",
        "readiness",
        "errors",
    }
    assert result["endpoint"] == "<configured endpoint>"
    assert result["errors"] == ["Meilisearch health check failed: TimeoutError"]
    assert "restricted-secret" not in json.dumps(result)


def test_diagnostics_whitelists_health_payload(monkeypatch, capsys):
    monkeypatch.setenv("MEILI_MCP_KEY", "restricted-secret")
    monkeypatch.setattr(
        diagnostics,
        "_get",
        lambda base, path, key, timeout=5.0: (
            (200, {"status": "available", "secret": "do-not-print"})
            if path == "/health"
            else (
                200,
                {
                    "primaryKey": "id",
                    "filterableAttributes": ["user"],
                    "sortableAttributes": [],
                },
            )
        ),
    )
    assert diagnostics.main() == 1
    output = capsys.readouterr().out
    result = json.loads(output)
    assert result["readiness"]["meilisearch"] == {"status": "available"}
    assert "do-not-print" not in output


def test_diagnostics_handles_malformed_health_payload(monkeypatch, capsys):
    monkeypatch.setenv("MEILI_MCP_KEY", "restricted-secret")
    monkeypatch.setattr(
        diagnostics, "_get", lambda *args, **kwargs: (200, ["not-an-object"])
    )
    assert diagnostics.main() == 1
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "fail"
    assert result["errors"] == ["Meilisearch health check failed: ValueError"]
    assert "restricted-secret" not in json.dumps(result)


def test_server_rejects_key_equal_to_master(monkeypatch):
    monkeypatch.setenv("MEILI_MCP_KEY", "same-secret")
    monkeypatch.setenv("MEILI_MASTER_KEY", "same-secret")
    with pytest.raises(RuntimeError, match="distinct"):
        server._configured_api_key()
