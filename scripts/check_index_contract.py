#!/usr/bin/env python3
"""Read-only diagnostic for the LibreChat Meilisearch index contract.

This command never writes index settings and never prints an API key. It uses
restricted `MEILI_MCP_KEY` (`MEILI_API_KEY` is accepted as a compatibility
alias) and rejects a key equal to `MEILI_MASTER_KEY`.
"""
from __future__ import annotations

import json
import os
import sys
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit, urlunsplit
from urllib.request import Request, urlopen


EXPECTED = {
    "messages": {"filterable": {"user", "conversationId"}},
    "convos": {"filterable": {"user"}},
}


def _get(base: str, path: str, key: str, timeout: float = 5.0):
    request = Request(
        base.rstrip("/") + path,
        headers={"Authorization": f"Bearer {key}", "Accept": "application/json"},
    )
    with urlopen(request, timeout=timeout) as response:
        return response.status, json.load(response)


def _safe_endpoint(base: str) -> str:
    """Expose only the transport/host/path; never echo URL credentials/query data."""
    try:
        parts = urlsplit(base)
        if not parts.scheme or not parts.netloc:
            return "<configured endpoint>"
        host = parts.hostname or ""
        if parts.port:
            host = f"{host}:{parts.port}"
    except ValueError:
        return "<configured endpoint>"
    return urlunsplit((parts.scheme, host, parts.path, "", ""))


def _output(base: str) -> dict:
    return {
        "status": "pass",
        "endpoint": _safe_endpoint(base),
        "authentication": "MEILI_MCP_KEY",
        "indexes": {},
        "readiness": {
            "health_checked": False,
            "note": "The MCP /health route is process liveness, not Meilisearch readiness.",
        },
        "errors": [],
    }


def _failure(message: str, base: str = "") -> int:
    output = _output(base)
    output["status"] = "fail"
    output["errors"] = [message]
    print(json.dumps(output, indent=2, sort_keys=True))
    return 1


def main() -> int:
    base = os.getenv("MEILI_HOST", os.getenv("MEILI_HTTP_ADDR", "http://localhost:7700"))
    key = os.getenv("MEILI_MCP_KEY") or os.getenv("MEILI_API_KEY")
    master_key = os.getenv("MEILI_MASTER_KEY")
    if not key:
        return _failure("MEILI_MCP_KEY is required; master keys are not accepted", base)
    if master_key and key == master_key:
        return _failure("MEILI_MCP_KEY must be distinct from MEILI_MASTER_KEY", base)

    output = _output(base)
    try:
        _, health = _get(base, "/health", key)
        if not isinstance(health, dict):
            raise ValueError("invalid health response")
        output["readiness"].update(
            health_checked=True,
            meilisearch={"status": health.get("status")},
        )
    except (HTTPError, URLError, TimeoutError, OSError, ValueError, TypeError) as exc:
        return _failure(f"Meilisearch health check failed: {exc.__class__.__name__}", base)

    failures = []
    for index_name, contract in EXPECTED.items():
        configured_name = os.getenv(
            "MEILI_MCP_MESSAGES_INDEX" if index_name == "messages" else "MEILI_MCP_CONVOS_INDEX",
            os.getenv(
                "MEILI_MESSAGES_INDEX" if index_name == "messages" else "MEILI_CONVOS_INDEX",
                index_name,
            ),
        )
        record = {"configured_name": configured_name}
        output["indexes"][index_name] = record
        encoded = quote(configured_name, safe="")
        try:
            _, info = _get(base, f"/indexes/{encoded}", key)
            _, settings = _get(base, f"/indexes/{encoded}/settings", key)
            if not isinstance(info, dict) or not isinstance(settings, dict):
                raise ValueError("invalid index response")
        except HTTPError as exc:
            if exc.code == 404:
                failures.append(f"missing index or settings: {configured_name}")
            else:
                failures.append(f"index diagnostics HTTP {exc.code}: {configured_name}")
            continue
        except (URLError, TimeoutError, OSError, ValueError, TypeError, AttributeError) as exc:
            failures.append(f"index diagnostics unavailable: {configured_name} ({exc.__class__.__name__})")
            continue

        filterable = set(settings.get("filterableAttributes") or [])
        sortable = settings.get("sortableAttributes") or []
        record.update(
            primary_key=info.get("primaryKey"),
            filterable_attributes=sorted(filterable),
            sortable_attributes=sortable,
            required_filterable_attributes=sorted(contract["filterable"]),
        )
        missing = contract["filterable"] - filterable
        if missing:
            failures.append(
                f"{configured_name} missing filterable attributes: {', '.join(sorted(missing))}"
            )

    if failures:
        output["status"] = "fail"
        output["errors"] = failures
    print(json.dumps(output, indent=2, sort_keys=True))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
