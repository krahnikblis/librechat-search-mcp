# Attribution and license

## Primary project skeleton

`librechat-search-mcp` is derived from the upstream Meilisearch MCP project:

- Upstream repository: https://github.com/meilisearch/meilisearch-mcp
- Upstream baseline: version 0.6.0
- License: MIT

The repository's `LICENSE` file is the governing license text and is retained unchanged. The Python module path `meilisearch_mcp` remains for compatibility with inherited source and imports; that name does not imply that this integration is maintained by or endorsed by Meilisearch.

This integration narrows the inherited surface for LibreChat: it exposes a restricted, read-only search and diagnostics contract over Streamable HTTP, with request-scoped identity and explicit administrative authorization. 

## Targeted integration

`LibreChat` in its current default Docker implementation form is the only tested setup:

- Upstream repository: https://github.com/danny-avila/LibreChat
- Upstream baseline: version v0.8.8-rc1
- License: MIT

LibreChat and Meilisearch remain separate upstream projects with their own licenses and policies. I offer my sincerest gratitude to their authors and contributors!

## Honorable mention

`codebase-memory-mcp` is a pretty amazing tool for agents! No code from that project is present here; rather, it enabled sharper and faster development 
by indexing the above projects for targeted execution traces and code inspection, within LibreChat, VS Code, and Hermes contexts! Solid recommendation!

- Upstream repository: https://github.com/DeusData/codebase-memory-mcp
- Upstream baseline: version v0.9.1-rc.1
- License: MIT
