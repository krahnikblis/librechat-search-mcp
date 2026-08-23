# Security and privacy

`librechat-search-mcp` is a narrow, read-only search service. It is not a privacy filter, a content sanitizer, or an authorization layer for LibreChat itself. Operators must secure the surrounding LibreChat, Docker, Meilisearch, network, and host environments.

## What is indexed and what can be returned

Search returns only fields allowlisted by this service. Normal message results contain `messageId`, `conversationId`, `sender`, and `text`; normal conversation results contain `conversationId`, `title`, and `tags`. Authorized administrative results additionally identify the selected `user`.

The text is whatever LibreChat indexed. Depending on the indexer and deployment, it can include user messages, assistant output, reasoning-like text, tool traces, prompts, or other sensitive content. This service cannot recover omitted content or determine whether indexed text is safe to disclose. Treat returned text and titles/tags as sensitive data.

## Provider, agent, and role limitations

The current contract does not provide trustworthy provider or agent provenance fields. Do not infer provider or agent from `sender`, model text, tool traces, titles, prompts, or arbitrary indexed metadata. Provider/agent filtering is deferred unless a future, version-pinned design proves immutable ingestion provenance, migration behavior, and privacy isolation.

`LIBRECHAT_USER_ROLE`, if present in a surrounding deployment, is supplemental context only. It never grants privilege, replaces the request identity, or enables cross-user search. Descriptions and caller prompts are guidance, not security controls.

## Identity and administrative transparency

Normal searches derive identity from the per-request `User-Id` header and apply the user filter in server code. Missing, empty, malformed, duplicate, or unavailable identity fails closed. Administrative searches require exact membership in `MEILI_MCP_ADMINS`; a target user is required unless `MEILI_MCP_ADMIN_SCOPE_ALL_USERS=true` is explicitly configured.

Administrators should tell users that authorized administrators can search indexed content under this policy, and should define who may be in the allowlist, what support/audit purposes are legitimate, and how requests are reviewed. This service does not provide an end-user consent, disclosure, deletion, or retention workflow. Apply LibreChat and organizational privacy, access, retention, and deletion policies separately.

## AI-provider exposure

Search results are returned to the calling LibreChat conversation and may therefore be included in a prompt sent to the configured AI provider. This service does not control provider logging, retention, training, region, staff access, or downstream observability. Configure LibreChat and the provider according to the organization’s data-handling policy; do not index content that the deployment is not permitted to send to that provider.

## Logs and retention

Structured service logs contain operational metadata such as timestamps, tool names, caller/result counts, startup and failure status. They are intended to avoid query text, message text, API keys, master keys, raw header values, and arbitrary document fields, but logs remain sensitive audit data and error behavior can change with dependencies. Container stderr logs may also exist.

Protect the configured `MEILI_MCP_LOG_DIR` bind mount and container logs from public volumes and web servers. Set and enforce an explicit retention period, access-control policy, backup policy, and deletion process for logs; Docker and host logging systems may retain copies beyond the file rotation period. Do not treat the documented log shape as a guarantee that no sensitive data can ever appear after an unreviewed dependency or configuration change.

## Restricted key and trust boundary

Use a dedicated Meilisearch key in `MEILI_MCP_KEY`, scoped to the configured indexes and only to `search`, `stats.get`, `metrics.get`, `indexes.get`, `settings.get`, and `version`. Never use `MEILI_MASTER_KEY` as a fallback or pass it to this service. Use `scripts/generate-restricted-key.sh` or `scripts/generate-restricted-key.ps1` to generate a local secret value, then provision the corresponding read-only Meilisearch key from a trusted administrator context. Follow the verification probes in the README, including the sentinel write-rejection check.

Keep the MCP service on the internal Compose network. Do not publish port 8000. A client that can reach the service may be able to forge headers, so network placement and the trusted LibreChat caller are part of the boundary; this service is not a substitute for network authentication.

## Deferred work

The supported publication path is Streamable HTTP. Stdio support is deferred because it lacks the current request-scoped identity contract. Provider/agent filtering, current-conversation enhancements, PeoplePicker, dynamic descriptions, metrics expansion, and graph/co-occurrence analytics remain separate research/backlog items, not supported capabilities or privacy guarantees. 

## Reporting

Do not include secrets, message text, raw IDs, or credentials in issue reports. Provide the deployment version, redacted configuration, reproduction steps, and relevant status codes. Rotate restricted keys if exposure is suspected.
