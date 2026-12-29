"""Allow `python -m slopberg.mcp` direct invocation for MCP clients."""

import sys

from slopberg.cli import main

if __name__ == "__main__":
    raise SystemExit(main(["mcp", *sys.argv[1:]]))
