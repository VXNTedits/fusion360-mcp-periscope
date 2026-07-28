"""Entry point: `python -m periscope_mcp`.

Registered with Claude Desktop and Claude Code as the server command. Kept
trivial so that an import error surfaces as a clean traceback on stderr rather
than a silent dead connection.
"""

from .server import main

if __name__ == "__main__":
    main()
