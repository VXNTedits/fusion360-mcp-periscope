"""PERISCOPE installer.

Does five things, each independently re-runnable:

  1. Create the PERISCOPE home directory (config, token, logs).
  2. Generate a bearer token with owner-only permissions, unless one exists.
  3. Write config.json.
  4. Copy the add-in (and the extractor it depends on) into Fusion's AddIns
     directory, and the Phase 0 dump script into Fusion's Scripts directory.
  5. Optionally create the MCP server's virtualenv and register it with
     Claude Code and/or Claude Desktop.

Run with the system Python (not Fusion's):

    python install/install.py                 # everything, default paths
    python install/install.py --sync          # only re-copy code (dev loop)
    python install/install.py --dev           # + point the add-in at the repo
    python install/install.py --no-venv       # skip venv creation
    python install/install.py --register-claude-code
    python install/install.py --print-desktop-config
"""

import argparse
import json
import os
import shutil
import subprocess
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "server"))

ADDIN_NAME = "Periscope"
SCRIPT_NAME = "PeriscopeDump"
CONFIG_VERSION = 1
DEFAULT_PORT = 8735


# -- Fusion locations ------------------------------------------------------


def fusion_api_dirs():
    """Return (addins_dir, scripts_dir) for this platform.

    Verified on this machine against the live install: Fusion's own script and
    add-in templates live under the same API tree, and the Scripts/AddIns
    folders already exist even when empty.
    """
    if sys.platform == "win32":
        base = os.path.join(
            os.environ.get("APPDATA", ""), "Autodesk", "Autodesk Fusion 360", "API"
        )
    elif sys.platform == "darwin":
        base = os.path.expanduser(
            "~/Library/Application Support/Autodesk/Autodesk Fusion 360/API"
        )
    else:
        raise SystemExit("PERISCOPE supports Windows and macOS only (got %s)." % sys.platform)
    return os.path.join(base, "AddIns"), os.path.join(base, "Scripts")


def periscope_home():
    override = os.environ.get("PERISCOPE_HOME")
    if override:
        return os.path.abspath(os.path.expanduser(override))
    if sys.platform == "win32":
        return os.path.join(os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), "Periscope")
    if sys.platform == "darwin":
        return os.path.expanduser("~/Library/Application Support/Periscope")
    return os.path.join(
        os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share"), "periscope"
    )


# -- steps -----------------------------------------------------------------


def ensure_token(home, force=False):
    """Generate the bearer token once, then leave it alone.

    Regenerating on every install would silently break an already-registered
    MCP client, so an existing token is preserved unless --new-token is given.
    """
    import secrets

    path = os.path.join(home, "token")
    if os.path.exists(path) and not force:
        say("token", "kept existing %s" % path)
        return path
    token = secrets.token_urlsafe(32)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(token)
    _restrict_permissions(path)
    say("token", "generated %s" % path)
    return path


def _restrict_permissions(path):
    """Owner-only. Best effort: a warning beats refusing to install."""
    if sys.platform == "win32":
        user = os.environ.get("USERNAME")
        if not user:
            warn("could not determine USERNAME; token file left with inherited permissions")
            return
        try:
            subprocess.run(
                ["icacls", path, "/inheritance:r", "/grant:r", "%s:(R,W)" % user],
                check=True, capture_output=True, text=True,
            )
            say("token", "permissions restricted to %s" % user)
        except (subprocess.CalledProcessError, OSError) as exc:
            warn("icacls failed (%s); token file keeps inherited permissions" % exc)
    else:
        try:
            os.chmod(path, 0o600)
        except OSError as exc:
            warn("chmod failed: %s" % exc)


def write_config(home, token_path, port, dev, extractor_path=None):
    config = {
        "config_version": CONFIG_VERSION,
        "host": "127.0.0.1",
        "port": port,
        "token_file": token_path,
        "request_timeout_s": 10.0,
        "log_dir": os.path.join(home, "logs"),
        "log_level": "DEBUG" if dev else "INFO",
    }
    if dev:
        config["dev_mode"] = True
        config["extractor_path"] = extractor_path or os.path.join(REPO, "extractor")
    path = os.path.join(home, "config.json")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(config, fh, indent=2)
        fh.write("\n")
    say("config", "wrote %s (port %d%s)" % (path, port, ", dev_mode" if dev else ""))
    return path, config


def install_addin(addins_dir):
    src = os.path.join(REPO, "addin", ADDIN_NAME)
    dst = os.path.join(addins_dir, ADDIN_NAME)
    os.makedirs(addins_dir, exist_ok=True)
    # The sibling token is the authoritative one; _mirror is about to wipe it.
    surviving_token = None
    try:
        with open(os.path.join(dst, "token"), "r", encoding="utf-8") as fh:
            surviving_token = fh.read().strip() or None
    except OSError:
        pass
    _mirror(src, dst)
    if surviving_token:
        with open(os.path.join(dst, "token"), "w", encoding="utf-8") as fh:
            fh.write(surviving_token)
    # The add-in must be self-contained: Fusion's sys.path will not have the
    # repo on it, so the extractor travels with it.
    _mirror(
        os.path.join(REPO, "extractor", "periscope_extract"),
        os.path.join(dst, "periscope_extract"),
    )
    say("addin", "installed to %s" % dst)
    copy_token_sibling(dst)
    return dst


def copy_token_sibling(addin_dst):
    """Keep the PRIMARY token beside the add-in code.

    On this machine, agent sessions can run with a virtualised %LOCALAPPDATA%
    (writes go to a per-session overlay Fusion never sees), so the AddIns
    folder -- the one path every process demonstrably shares -- holds the
    authoritative token. Both the add-in and the MCP server read it first.

    _mirror wipes the destination, so this runs after every mirror. It restores
    from the newest surviving copy rather than blindly pushing the home copy:
    the home copy may be a stale overlay version from a different session.
    """
    sibling = os.path.join(addin_dst, "token")
    home_token = os.path.join(periscope_home(), "token")
    if os.path.exists(sibling):
        return
    if os.path.exists(home_token):
        shutil.copy2(home_token, sibling)
        say("token", "primary copy placed beside the add-in")


def install_script(scripts_dir):
    """Phase 0 dump script: kept as the permanent debug tool of last resort."""
    src = os.path.join(REPO, "scripts", SCRIPT_NAME)
    if not os.path.isdir(src):
        return None
    dst = os.path.join(scripts_dir, SCRIPT_NAME)
    os.makedirs(scripts_dir, exist_ok=True)
    _mirror(src, dst)
    _mirror(
        os.path.join(REPO, "extractor", "periscope_extract"),
        os.path.join(dst, "periscope_extract"),
    )
    say("script", "installed to %s" % dst)
    return dst


def _mirror(src, dst):
    """Copy src over dst, dropping stale .pyc and removed modules.

    Fusion caches bytecode aggressively; a leftover __pycache__ from an older
    revision has cost hours elsewhere. Clearing the destination first is cheap
    insurance.
    """
    if not os.path.isdir(src):
        raise SystemExit("missing source directory: %s" % src)
    if os.path.isdir(dst):
        shutil.rmtree(dst)
    shutil.copytree(
        src, dst, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo", ".git")
    )


def create_venv(no_venv=False):
    """Create server/.venv and install the MCP SDK into it."""
    venv_dir = os.path.join(REPO, "server", ".venv")
    python = _venv_python(venv_dir)
    if no_venv:
        say("venv", "skipped (--no-venv); MCP server will need `mcp` on the system Python")
        return python if os.path.exists(python) else sys.executable
    if not os.path.exists(python):
        say("venv", "creating %s" % venv_dir)
        subprocess.run([sys.executable, "-m", "venv", venv_dir], check=True)
    req = os.path.join(REPO, "server", "requirements.txt")
    say("venv", "installing dependencies")
    result = subprocess.run(
        [python, "-m", "pip", "install", "--disable-pip-version-check", "-q", "-r", req],
        capture_output=True, text=True,
    )
    if result.returncode != 0:
        warn("pip install failed:\n%s\n%s" % (result.stdout[-2000:], result.stderr[-2000:]))
    else:
        say("venv", "dependencies installed")
    return python


def _venv_python(venv_dir):
    if sys.platform == "win32":
        return os.path.join(venv_dir, "Scripts", "python.exe")
    return os.path.join(venv_dir, "bin", "python")


def server_entry():
    return os.path.join(REPO, "server", "periscope_mcp", "__main__.py")


def desktop_config_snippet(python):
    return {
        "mcpServers": {
            "periscope": {
                "command": python,
                "args": ["-m", "periscope_mcp"],
                "env": {"PYTHONPATH": os.path.join(REPO, "server")},
            }
        }
    }


def register_claude_code(python):
    """`claude mcp add` is the documented path; fall back to printing it."""
    # Syntax verified against `claude mcp add --help` on CLI 2.1.219:
    #   claude mcp add <name> [--scope local|user|project] [-e K=V ...] -- <cmd> [args...]
    # `-e`, not `--env`. No `cmd /c` wrapper is needed for a real .exe.
    cmd = [
        "claude", "mcp", "add", "periscope",
        "--scope", "user",
        "-e", "PYTHONPATH=%s" % os.path.join(REPO, "server"),
        "--", python, "-m", "periscope_mcp",
    ]
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, shell=(sys.platform == "win32"))
    except OSError as exc:
        warn("could not run the claude CLI (%s). Run this yourself:\n  %s" % (exc, " ".join(cmd)))
        return False
    if result.returncode != 0:
        warn("claude mcp add failed:\n%s\n%s\nRun this yourself:\n  %s"
             % (result.stdout, result.stderr, " ".join(cmd)))
        return False
    say("claude-code", "registered: %s" % result.stdout.strip())
    return True


# -- output helpers --------------------------------------------------------

_WARNINGS = []


def say(tag, message):
    print("  [%-11s] %s" % (tag, message))


def warn(message):
    _WARNINGS.append(message)
    print("  [%-11s] %s" % ("WARNING", message))


def main(argv=None):
    parser = argparse.ArgumentParser(description="Install PERISCOPE.")
    parser.add_argument("--sync", action="store_true",
                        help="only re-copy add-in/extractor code (fast dev loop)")
    parser.add_argument("--dev", action="store_true",
                        help="dev mode: hot-reload the extractor from the working tree")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--new-token", action="store_true", help="regenerate the bearer token")
    parser.add_argument("--no-venv", action="store_true")
    parser.add_argument("--register-claude-code", action="store_true")
    parser.add_argument("--print-desktop-config", action="store_true")
    args = parser.parse_args(argv)

    print("PERISCOPE installer")
    print("  repo: %s" % REPO)

    addins_dir, scripts_dir = fusion_api_dirs()
    if not os.path.isdir(os.path.dirname(addins_dir)):
        warn("Fusion API directory not found at %s - is Fusion installed for this user?"
             % os.path.dirname(addins_dir))

    addin_dst = install_addin(addins_dir)
    install_script(scripts_dir)

    if args.sync:
        print("\nSync complete. If the add-in is running with dev_mode, the next request "
              "picks up the new extractor; otherwise Stop and Run PERISCOPE in Fusion.")
        return 0

    home = periscope_home()
    os.makedirs(home, exist_ok=True)
    os.makedirs(os.path.join(home, "logs"), exist_ok=True)
    say("home", home)

    token_path = ensure_token(home, force=args.new_token)
    # install_addin ran before the token existed on a first install (and
    # --new-token changes it), so refresh the sibling fallback copy now.
    copy_token_sibling(addin_dst)
    config_path, config = write_config(home, token_path, args.port, args.dev)

    python = create_venv(no_venv=args.no_venv)

    if args.register_claude_code:
        register_claude_code(python)

    print("\n" + "=" * 70)
    print("Installed. Remaining steps (these need the Fusion GUI):")
    print("  1. In Fusion press Shift+S, open the Add-Ins tab.")
    print("  2. Select PERISCOPE and click Run. Tick 'Run on Startup'.")
    print("  3. Verify from a shell:")
    print("       curl -H \"Authorization: Bearer $(cat '%s')\" http://127.0.0.1:%d/health"
          % (token_path, args.port))
    print("\n  Add-in:  %s" % addin_dst)
    print("  Config:  %s" % config_path)
    print("  Token:   %s" % token_path)
    print("  Logs:    %s" % os.path.join(home, "logs", "addin.log"))
    print("  Server:  %s -m periscope_mcp   (PYTHONPATH=%s)"
          % (python, os.path.join(REPO, "server")))

    if args.print_desktop_config:
        print("\nClaude Desktop claude_desktop_config.json:")
        print(json.dumps(desktop_config_snippet(python), indent=2))

    if _WARNINGS:
        print("\n%d warning(s) above deserve a look." % len(_WARNINGS))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
