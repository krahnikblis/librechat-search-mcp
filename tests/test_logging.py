import json
import time

from src.meilisearch_mcp.logging import MCPLogger


def test_configured_file_logging_survives_early_module_logger(tmp_path):
    """A later configured logger must still write despite an early console logger."""
    name = "test-librechat-search-mcp-file-logging"
    early_logger = MCPLogger(name)
    configured_logger = MCPLogger(name, str(tmp_path))

    try:
        configured_logger.info("startup", component="mcp")
        log_file = tmp_path / f"librechat-search-mcp-{time.strftime('%Y-%m-%d')}.log"
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline and not log_file.exists():
            time.sleep(0.01)

        assert log_file.exists()
        entries = [json.loads(line) for line in log_file.read_text().splitlines()]
        assert entries[-1]["message"] == "startup"
        assert entries[-1]["component"] == "mcp"
    finally:
        configured_logger.shutdown()
