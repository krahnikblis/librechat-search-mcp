# Deployment guide

This project is a LibreChat Compose integration. The supported deployment is a Docker Compose service on the same internal network as LibreChat and Meilisearch. It is not a standalone public HTTP service and it does not currently support stdio or non-Docker hosting.

## Configuration order

1. Copy or merge `.env.example`, `docker-compose.override.yml.example`, and `librechat.yaml.example` into the parent LibreChat Compose project. Do not overwrite unrelated settings.
2. Create a dedicated Meilisearch key with only `search`, `stats.get`, `metrics.get`, `indexes.get`, `settings.get`, and `version`, scoped to the configured message and conversation indexes. The key must not include document writes, settings writes, key management, task cancellation, or `*`.
3. Generate and validate that key with `scripts/generate-restricted-key.sh` or `scripts/generate-restricted-key.ps1`. Store it only as `MEILI_MCP_KEY`; never use `MEILI_MASTER_KEY` as a fallback.
4. Set `MEILI_MCP_ADMINS` to a comma-separated exact list of authorized LibreChat user IDs. Keep `MEILI_MCP_ADMIN_SCOPE_ALL_USERS=false` unless a documented, approved all-user administrative policy is intended.
5. Merge the LibreChat MCP headers exactly as shown in `librechat.yaml.example`. LibreChat must substitute `User-Id` per request; literal IDs or model-supplied identity are not equivalent.
6. Run `docker compose config`, build/recreate the service, inspect health and logs, and run `scripts/check_index_contract.py` inside the container.
7. Validate fresh-session tool discovery and two-user isolation against the real deployment. Local tests do not prove caller header propagation or network isolation.

## Network and names

This project in the context of the default LibreChat Docker Compose:
```yaml
services:
  api:
    container_name: LibreChat
  admin-panel:
    container_name: admin-panel
  mongodb:
    container_name: chat-mongodb
  meilisearch:
    container_name: chat-meilisearch
  vectordb:
    container_name: vectordb
  rag_api:
    container_name: rag_api
  librechat-search-mcp:
    container_name: search-mcp
```

The Compose example uses service/DNS name `librechat-search-mcp` and internal URL `http://librechat-search-mcp:8000/mcp`. It exposes port 8000 to the Compose network but publishes no host `ports` entry. `chat-search` is the MCP-visible server identity; `librechat-search-mcp` is the repository, image, service, and log identity.

The example intentionally sets `container_name: search-mcp`. This gives stable ad-hoc `docker exec search-mcp ...` behavior, but container names are host-global: a second Compose project using the example can collide and fail to start. If multiple stacks share a host, remove `container_name` and use the Compose service name (`docker compose exec meilisearch ...`, or the project-qualified container selected by Compose) instead. Do not confuse the MCP service with the upstream `meilisearch` database service.

The key helpers default to the existing LibreChat Meilisearch container name `chat-meilisearch` and `meilisearch` service name. If you have configured differently, set `MEILI_CONTAINER` explicitly before running a helper. The helper executes requests inside that Meilisearch container, not inside the MCP container.

## Data boundary

The service receives indexed LibreChat content and can return it to the calling conversation, where it may be sent to the configured AI provider. Keep the service internal, restrict host and log access, and apply the deployment's privacy, retention, deletion, and provider policy. See [SECURITY.md](../SECURITY.md).

## Attribution

This is a standalone LibreChat integration derived from Meilisearch MCP v0.6.0. See [ATTRIBUTION.md](../ATTRIBUTION.md) for upstream links and licenses. It is not maintained or endorsed by Meilisearch or LibreChat.
