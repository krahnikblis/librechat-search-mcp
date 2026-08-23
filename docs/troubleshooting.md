# Troubleshooting

## `docker compose config` fails

Run it from the parent LibreChat Compose directory, where the merged `.env`, base Compose file, and override file live. Confirm `MEILI_MCP_KEY` and `MEILI_MCP_ADMINS` are set. The example intentionally fails closed when either required value is absent. Check that the override's build context is `./librechat-search-mcp`.

## The MCP service cannot reach Meilisearch

The MCP container must use the Compose DNS name and bridge port:

```text
MEILI_HOST=http://meilisearch:7700
```

Do not substitute LibreChat's host-facing `MEILI_HOST=http://0.0.0.0:7700` in the MCP service. Confirm both services are on the same Compose network and that the `meilisearch` service is running. `health-check` reports process/backend availability only; use `scripts/check_index_contract.py` for index readiness.

## Restricted-key generation cannot find a container

The helpers default to the existing LibreChat container name `chat-meilisearch`, while this repository's example uses `meilisearch` as the Compose service and `search-mcp` as the MCP container. Set the actual database container explicitly, for example:

```bash
MEILI_CONTAINER=meilisearch ./librechat-search-mcp/scripts/generate-restricted-key.sh
```

On PowerShell:

```powershell
$env:MEILI_CONTAINER = 'meilisearch'
.\\librechat-search-mcp\\scripts\\generate-restricted-key.ps1
```

Run the helper from the parent LibreChat directory. It needs the parent `.env` and a running Meilisearch container. A generated key is not proof that its permissions are correct: require successful read probes and a rejected sentinel DELETE.

## `/metrics` or `get-index-metrics` fails

Meilisearch may require its experimental metrics feature. The helper and diagnostic tool report the backend response; do not broaden the key or use the master key to force success. Treat metrics as unavailable until the exact deployed Meilisearch version and feature policy are reviewed.

## Tools are missing in LibreChat

Start a fresh conversation or refresh the MCP tool list after changing `librechat.yaml`. Confirm the server entry is named `chat-search`, uses `streamable-http`, and points to `http://librechat-search-mcp:8000/mcp`. If private MCP destinations are blocked, merge the allowlist entries without deleting other intentional MCP origins.

## Searches fail or return no results

Confirm LibreChat is sending exactly one substituted `User-Id` header and that both indexes contain the expected `user` attribute. Normal searches cannot accept a target user or raw Meilisearch filter. The service suppresses the current conversation by default and may return fewer than the requested limit after sender/conversation post-filtering; this is expected, not evidence of cross-user access.

## Logs are absent or unexpectedly exposed

The service writes JSON-lines files under `/var/log/librechat-search-mcp`; the Compose example mounts that directory to `MEILI_MCP_LOG_HOST_DIR`. Pre-create the host directory with ownership suitable for the image user, then inspect `docker compose logs` and the host mount. Keep the mount private: logs are sensitive audit data, and Docker/host logging may retain copies beyond daily file rotation.

## `search-mcp` name collision

`container_name: search-mcp` is convenient but host-global. If another Compose project already owns that name, remove the `container_name` line and use the Compose service name for commands. The MCP URL and service-to-service DNS name remain `librechat-search-mcp`; this change does not make the service public.

When reporting a problem, include the image/version, redacted Compose configuration, command, status code, and sanitized error. Never include API keys, master keys, message text, raw user IDs, cookies, or bearer tokens.
