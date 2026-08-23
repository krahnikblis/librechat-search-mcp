# Use a supported slim image for a small production container.
FROM python:3.12-slim

# librechat-search-mcp logs use the product name; the package and User-Agent
# retain the upstream module identity for compatibility.
WORKDIR /app

# The Compose bind mount overlays this path in production; keeping it in the
# image also makes the configured path usable when the image runs standalone.
RUN install -d -m 0755 /var/log/librechat-search-mcp

# Install only the runtime package needed by the healthcheck.
RUN apt-get update && \
    apt-get install -y --no-install-recommends curl && \
    rm -rf /var/lib/apt/lists/*

# Install uv for fast, reproducible package installation.
RUN curl -LsSf https://astral.sh/uv/install.sh | sh
ENV PATH="/root/.local/bin:${PATH}"

# Copy dependency metadata first so dependency layers are cacheable.
COPY pyproject.toml uv.lock README.md ./
COPY src/ ./src/
# Keep the read-only deployment diagnostic in the runtime image so operators
# can run it from the same network namespace as the MCP service.
COPY scripts/ ./scripts/

# Install the project from uv.lock. `uv pip install .` would resolve the
# unpinned `mcp>=...` requirement afresh and can select an incompatible SDK.
RUN uv sync --frozen --no-dev

# The restricted key is supplied by Compose/.env. Never put the LibreChat
# user replacement token or a Meilisearch master key in this image.
ENV MEILI_HOST=http://meilisearch:7700 \
    MEILI_MCP_MESSAGES_INDEX=messages \
    MEILI_MCP_CONVOS_INDEX=convos \
    MEILI_MCP_HOST=0.0.0.0 \
    MEILI_MCP_PORT=8000 \
    MEILI_MCP_TRANSPORT=http \
    MEILI_MCP_LOG_DIR=/var/log/librechat-search-mcp

# Run the native Streamable HTTP MCP server.
EXPOSE 8000
HEALTHCHECK --interval=300s --timeout=5s --start-period=10s --retries=5 CMD curl --fail http://127.0.0.1:8000/health || exit 1
CMD ["uv", "run", "--no-dev", "librechat-search-mcp"]
