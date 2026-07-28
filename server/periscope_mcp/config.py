"""PERISCOPE shared configuration resolution (MCP server side).

!!! KEEP IN SYNC with addin/Periscope/periscope_bridge/config.py !!!
Everything between the SYNC-BEGIN and SYNC-END markers must be byte-identical
in both files. tests/test_config_sync.py enforces this.

The duplication is deliberate: the add-in runs inside Fusion's embedded
interpreter with no access to this package, and this package must not depend on
a path inside Fusion's AddIns directory. Forty lines copied beats a build step.
"""

# --- SYNC-BEGIN ---------------------------------------------------------
# Canonical PERISCOPE config resolution. Duplicated verbatim in the add-in
# and the MCP server so that neither has to import the other.

import json
import os
import sys

CONFIG_VERSION = 1
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8735
DEFAULT_REQUEST_TIMEOUT_S = 10.0

# Field names in config.json. Kept as constants so a typo fails fast.
K_VERSION = "config_version"
K_HOST = "host"
K_PORT = "port"
K_TOKEN_FILE = "token_file"
K_TIMEOUT = "request_timeout_s"
K_LOG_DIR = "log_dir"
K_LOG_LEVEL = "log_level"


def periscope_home():
    """Directory holding config.json, the token file and logs.

    Overridable with the PERISCOPE_HOME environment variable, which is how the
    test harness points both processes at a scratch directory.
    """
    override = os.environ.get("PERISCOPE_HOME")
    if override:
        return os.path.abspath(os.path.expanduser(override))
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
        return os.path.join(base, "Periscope")
    if sys.platform == "darwin":
        return os.path.expanduser("~/Library/Application Support/Periscope")
    base = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    return os.path.join(base, "periscope")


def config_path():
    return os.path.join(periscope_home(), "config.json")


def default_config():
    home = periscope_home()
    return {
        K_VERSION: CONFIG_VERSION,
        K_HOST: DEFAULT_HOST,
        K_PORT: DEFAULT_PORT,
        K_TOKEN_FILE: os.path.join(home, "token"),
        K_TIMEOUT: DEFAULT_REQUEST_TIMEOUT_S,
        K_LOG_DIR: os.path.join(home, "logs"),
        K_LOG_LEVEL: "INFO",
    }


def load_config():
    """Return (config_dict, source) where source is the path used or None.

    Missing config is not an error here: defaults are usable, and the caller
    decides whether an absent token file is fatal. This keeps `/health`
    diagnosable on a half-installed system instead of crashing at import.
    """
    cfg = default_config()
    path = config_path()
    source = path
    try:
        with open(path, "r", encoding="utf-8") as fh:
            loaded = json.load(fh)
    except (OSError, ValueError):
        loaded, source = None, None
    if isinstance(loaded, dict):
        for key, value in loaded.items():
            cfg[key] = value
    # Environment always wins over the file, for ad-hoc testing. Applied after
    # the read-or-not branch: an early return here would make PERISCOPE_PORT
    # silently do nothing on a system with no config.json, which is exactly the
    # system most likely to be relying on it.
    env_port = os.environ.get("PERISCOPE_PORT")
    if env_port:
        try:
            cfg[K_PORT] = int(env_port)
        except ValueError:
            pass
    env_host = os.environ.get("PERISCOPE_HOST")
    if env_host:
        cfg[K_HOST] = env_host
    return cfg, source


def read_token(cfg):
    """Read the bearer token, or return None if it is unavailable."""
    return read_token_with_reason(cfg)[0]


def read_token_with_reason(cfg):
    """Return (token, reason). `reason` is None on success, else why it failed.

    "Missing" and "unreadable" need different fixes, and reporting one as the
    other sends the user to reinstall when the real problem is a permission or
    a lock. Same principle as everywhere else here: never claim to know
    something we do not.
    """
    env_token = os.environ.get("PERISCOPE_TOKEN")
    if env_token and env_token.strip():
        return env_token.strip(), None
    token_file = cfg.get(K_TOKEN_FILE)
    if not token_file:
        return None, "no token_file is configured"
    try:
        with open(token_file, "r", encoding="utf-8") as fh:
            token = fh.read().strip()
    except FileNotFoundError:
        return None, "token file does not exist: {0}".format(token_file)
    except OSError as exc:
        return None, "cannot read {0}: {1}: {2}".format(
            token_file, type(exc).__name__, exc
        )
    if not token:
        return None, "token file is empty: {0}".format(token_file)
    return token, None


def diagnose():
    """Explain exactly what PERISCOPE can and cannot read, with real errors.

    Used in the add-in's startup log and surfaced by /health, so a broken
    install is diagnosable from outside without guessing.
    """
    path = config_path()
    report = {
        "home": periscope_home(),
        "config_path": path,
        "config_exists": os.path.exists(path),
        "env": {
            name: os.environ.get(name)
            for name in ("PERISCOPE_HOME", "PERISCOPE_PORT", "PERISCOPE_HOST")
            if os.environ.get(name)
        },
    }
    try:
        with open(path, "r", encoding="utf-8") as fh:
            json.load(fh)
        report["config_readable"] = True
    except FileNotFoundError:
        report["config_readable"] = False
        report["config_error"] = "does not exist"
    except OSError as exc:
        report["config_readable"] = False
        report["config_error"] = "{0}: {1}".format(type(exc).__name__, exc)
    except ValueError as exc:
        report["config_readable"] = False
        report["config_error"] = "invalid JSON: {0}".format(exc)

    cfg, _ = load_config()
    token, reason = read_token_with_reason(cfg)
    report["token_file"] = cfg.get(K_TOKEN_FILE)
    report["token_readable"] = token is not None
    if reason:
        report["token_error"] = reason
    return report


def base_url(cfg):
    return "http://{0}:{1}".format(cfg.get(K_HOST, DEFAULT_HOST), cfg.get(K_PORT, DEFAULT_PORT))

# --- SYNC-END -----------------------------------------------------------
