"""Register the PERISCOPE MCP server with Claude Desktop and Claude Code.

Kept separate from install.py because it touches files that belong to other
applications. Two rules govern everything here:

  * **Merge, never replace.** claude_desktop_config.json holds unrelated
    top-level keys (`preferences`, `coworkUserFilesPath` on this machine). The
    official docs say to "replace the contents"; that advice is wrong for any
    real installation.
  * **Back up before writing.** A timestamped copy goes next to the original,
    so a bad merge is one file-rename away from being undone.

Usage:
    python install/register.py --show          # print what would change
    python install/register.py --desktop       # write Claude Desktop config
    python install/register.py --claude-code   # run `claude mcp add`
    python install/register.py --all
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SERVER_NAME = "periscope"

# Reserved by Claude Code; registering one of these silently fails.
RESERVED_NAMES = {"workspace", "claude-in-chrome", "computer-use", "Claude Preview", "Claude Browser"}


def venv_python():
    if sys.platform == "win32":
        path = os.path.join(REPO, "server", ".venv", "Scripts", "python.exe")
    else:
        path = os.path.join(REPO, "server", ".venv", "bin", "python")
    return path if os.path.exists(path) else sys.executable


def server_entry():
    return {
        "command": venv_python(),
        "args": ["-m", "periscope_mcp"],
        "env": {"PYTHONPATH": os.path.join(REPO, "server")},
    }


# -- Claude Desktop --------------------------------------------------------


def desktop_config_path():
    if sys.platform == "win32":
        return os.path.join(os.environ.get("APPDATA", ""), "Claude", "claude_desktop_config.json")
    if sys.platform == "darwin":
        return os.path.expanduser(
            "~/Library/Application Support/Claude/claude_desktop_config.json"
        )
    return os.path.expanduser("~/.config/Claude/claude_desktop_config.json")


def register_desktop(dry_run=False):
    path = desktop_config_path()
    if not os.path.exists(path):
        print("  Claude Desktop config not found at %s" % path)
        print("  Claude Desktop may not be installed, or has never been run.")
        if dry_run:
            return False
        os.makedirs(os.path.dirname(path), exist_ok=True)
        config = {}
    else:
        with open(path, "r", encoding="utf-8") as fh:
            try:
                config = json.load(fh)
            except ValueError as exc:
                print("  REFUSING to touch %s: it is not valid JSON (%s)." % (path, exc))
                print("  Fix or remove the file, then re-run.")
                return False

    servers = config.setdefault("mcpServers", {})
    existing = servers.get(SERVER_NAME)
    entry = server_entry()
    if existing == entry:
        print("  Claude Desktop already registered with identical settings; nothing to do.")
        return True

    if dry_run:
        print("  Would write to %s:" % path)
        print(json.dumps({SERVER_NAME: entry}, indent=4))
        if existing:
            print("  (replacing the existing 'periscope' entry)")
        others = sorted(k for k in servers if k != SERVER_NAME)
        print("  Preserving %d other server(s): %s" % (len(others), ", ".join(others) or "none"))
        print("  Preserving %d other top-level key(s): %s" % (
            len(config) - 1, ", ".join(sorted(k for k in config if k != "mcpServers")) or "none"))
        return True

    backup = "%s.periscope-backup-%s" % (path, time.strftime("%Y%m%d-%H%M%S"))
    if os.path.exists(path):
        shutil.copy2(path, backup)
        print("  Backed up to %s" % backup)

    servers[SERVER_NAME] = entry
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(config, fh, indent=2)
        fh.write("\n")
    print("  Registered with Claude Desktop: %s" % path)
    print("  Quit Claude Desktop completely (tray icon -> Quit) and reopen it; closing")
    print("  the window is not enough for it to reload MCP servers.")
    return True


# -- Claude Code -----------------------------------------------------------


def claude_cli():
    """The CLI is not always on PATH; it lives under %APPDATA%\\Claude\\claude-code."""
    found = shutil.which("claude")
    if found:
        return found
    if sys.platform == "win32":
        base = os.path.join(os.environ.get("APPDATA", ""), "Claude", "claude-code")
        if os.path.isdir(base):
            versions = sorted(os.listdir(base), reverse=True)
            for version in versions:
                candidate = os.path.join(base, version, "claude.exe")
                if os.path.exists(candidate):
                    return candidate
    return None


def register_claude_code(dry_run=False, scope="user"):
    if SERVER_NAME in RESERVED_NAMES:
        print("  '%s' is a reserved Claude Code server name." % SERVER_NAME)
        return False
    cli = claude_cli()
    entry = server_entry()
    # Verified against `claude mcp add --help` (CLI 2.1.219):
    #   claude mcp add <name> [--scope local|user|project] [-e K=V ...] -- <cmd> [args...]
    # `-e`, not `--env`. No cmd /c wrapper is needed for a real .exe.
    argv = [
        cli or "claude", "mcp", "add", SERVER_NAME,
        "--scope", scope,
        "-e", "PYTHONPATH=%s" % entry["env"]["PYTHONPATH"],
        "--", entry["command"], *entry["args"],
    ]
    printable = " ".join('"%s"' % a if " " in a else a for a in argv)

    if cli is None:
        print("  Claude Code CLI not found. Run this yourself from a terminal:")
        print("    %s" % printable)
        return False
    if dry_run:
        print("  Would run: %s" % printable)
        return True

    result = subprocess.run(argv, capture_output=True, text=True)
    if result.returncode != 0:
        combined = (result.stdout + result.stderr).strip()
        if "already exists" in combined:
            print("  Claude Code already has a 'periscope' server. Remove it first with:")
            print("    claude mcp remove %s --scope %s" % (SERVER_NAME, scope))
            return False
        print("  `claude mcp add` failed (exit %d):\n%s" % (result.returncode, combined))
        print("  Run this yourself:\n    %s" % printable)
        return False
    print("  Registered with Claude Code (%s scope): %s" % (scope, result.stdout.strip()))
    return True


def main(argv=None):
    parser = argparse.ArgumentParser(description="Register PERISCOPE with Claude clients.")
    parser.add_argument("--desktop", action="store_true")
    parser.add_argument("--claude-code", action="store_true")
    parser.add_argument("--all", action="store_true")
    parser.add_argument("--show", action="store_true", help="dry run: print, change nothing")
    parser.add_argument("--scope", default="user", choices=["local", "user", "project"])
    args = parser.parse_args(argv)

    do_desktop = args.desktop or args.all or args.show
    do_code = args.claude_code or args.all or args.show
    if not (do_desktop or do_code):
        parser.error("choose --desktop, --claude-code, --all or --show")

    print("PERISCOPE registration%s" % ("  (dry run)" if args.show else ""))
    print("  server command: %s -m periscope_mcp" % venv_python())
    print("  PYTHONPATH:     %s" % os.path.join(REPO, "server"))
    print()

    if do_desktop:
        print("Claude Desktop:")
        register_desktop(dry_run=args.show)
        print()
    if do_code:
        print("Claude Code:")
        register_claude_code(dry_run=args.show, scope=args.scope)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
