"""Entry point: ``python -m github_mcp`` or the ``github-mcp`` console script."""

from __future__ import annotations

import argparse
import logging
import sys

from github_mcp.config import Settings
from github_mcp.logging_config import configure_logging
from github_mcp.server import create_server


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="github-mcp", description="GitHub MCP server")
    parser.add_argument(
        "--transport",
        choices=["stdio", "http"],
        default="stdio",
        help="stdio (default, for local clients) or Streamable HTTP (experimental extension)",
    )
    parser.add_argument("--host", default="127.0.0.1", help="HTTP bind address (http only)")
    parser.add_argument("--port", type=int, default=8000, help="HTTP port (http only)")
    args = parser.parse_args(argv)

    settings = Settings.from_env()
    configure_logging(settings.log_level)
    log = logging.getLogger("github_mcp")

    if args.transport == "http":
        log.warning(
            "Streamable HTTP has NO authentication here: anyone who can reach %s:%d can use your "
            "GitHub token. Keep it bound to localhost.", args.host, args.port,
        )
    server = create_server(settings, host=args.host, port=args.port)

    try:
        server.run(transport="stdio" if args.transport == "stdio" else "streamable-http")
    except KeyboardInterrupt:
        log.info("Interrupted; shutting down")
        sys.exit(0)


if __name__ == "__main__":
    main()