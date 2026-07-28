"""HTTP client for the in-Fusion bridge.

Contains zero Fusion knowledge: it moves JSON over loopback, applies the bearer
token, and turns transport failures into the same typed error taxonomy the
bridge itself uses. Everything above this layer sees one exception type with a
code on it.
"""

import json
import logging
import os
import socket
import sys
import time
import urllib.error
import urllib.request

from . import config as cfg_mod
from .errors import PeriscopeError, BRIDGE_UNREACHABLE, AUTH_FAILED, FUSION_BUSY, INTERNAL

LOG = logging.getLogger("periscope.bridge")

# Deliberately above the add-in's own main-thread wait so that the bridge's
# "Fusion is busy" answer wins the race and reaches the user, instead of a
# generic client-side timeout that says nothing useful.
TIMEOUT_MARGIN_S = 5.0
# A dead port must be reported fast: the spec allows 3 s for bridge_unreachable
# and users hit this constantly (Fusion closed, add-in not started).
CONNECT_PROBE_TIMEOUT_S = 0.6


class Bridge:
    def __init__(self, config=None, config_path=None):
        if config is None:
            config, config_path = cfg_mod.load_config()
        self.config = config
        self.config_path = config_path
        self.host = config.get(cfg_mod.K_HOST, cfg_mod.DEFAULT_HOST)
        self.port = int(config.get(cfg_mod.K_PORT, cfg_mod.DEFAULT_PORT))
        self.base = "http://{0}:{1}".format(self.host, self.port)
        self.bridge_timeout = float(
            config.get(cfg_mod.K_TIMEOUT, cfg_mod.DEFAULT_REQUEST_TIMEOUT_S)
        )
        self.http_timeout = self.bridge_timeout + TIMEOUT_MARGIN_S
        self._token = resolve_token(config)

    # -- token -----------------------------------------------------------

    def _token_or_raise(self):
        if not self._token:
            # Re-read once: the token may have been generated after we started.
            self._token = resolve_token(self.config)
        if not self._token:
            raise PeriscopeError(
                AUTH_FAILED,
                "PERISCOPE has no bearer token, so it cannot talk to Fusion.",
                fix="Run `python install/install.py` to generate one, then restart this MCP client.",
                detail="Looked for {0} and {1}".format(
                    _sibling_token_path(), self.config.get(cfg_mod.K_TOKEN_FILE)
                ),
            )
        return self._token

    def _refresh_token(self):
        """Pick up a token regenerated since start-up before giving up on auth."""
        fresh = resolve_token(self.config)
        if fresh and fresh != self._token:
            self._token = fresh
            return True
        return False

    # -- requests ---------------------------------------------------------

    def get(self, path, params=None, timeout=None, _retry_auth=True):
        url = self.base + path
        if params:
            from urllib.parse import urlencode

            clean = {k: v for k, v in params.items() if v is not None and v != ""}
            if clean:
                url += "?" + urlencode(clean)

        request = urllib.request.Request(url, method="GET")
        request.add_header("Authorization", "Bearer " + self._token_or_raise())
        request.add_header("Accept", "application/json")
        # No Origin header: the bridge rejects anything that carries one.

        started = time.time()
        try:
            with urllib.request.urlopen(request, timeout=timeout or self.http_timeout) as response:
                body = response.read()
        except urllib.error.HTTPError as exc:
            payload = _read_error_body(exc)
            code = (payload.get("error") or {}).get("code")
            if code == AUTH_FAILED and _retry_auth and self._refresh_token():
                return self.get(path, params, timeout, _retry_auth=False)
            raise _from_http_error(exc, payload)
        except urllib.error.URLError as exc:
            raise self._unreachable(exc)
        except socket.timeout as exc:
            raise PeriscopeError(
                FUSION_BUSY,
                "Fusion did not answer within {0:.0f}s.".format(timeout or self.http_timeout),
                detail=str(exc),
            )
        except OSError as exc:
            raise self._unreachable(exc)

        elapsed_ms = round((time.time() - started) * 1000.0, 1)
        try:
            envelope = json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            raise PeriscopeError(
                INTERNAL,
                "The PERISCOPE bridge returned something that is not JSON.",
                detail="{0}: {1}".format(type(exc).__name__, body[:400]),
            )

        if not envelope.get("ok"):
            error = envelope.get("error") or {}
            raise PeriscopeError(
                error.get("code", INTERNAL),
                error.get("message", "The bridge reported a failure with no detail."),
                fix=error.get("fix"),
                detail=error.get("detail"),
            )
        envelope.setdefault("round_trip_ms", elapsed_ms)
        return envelope

    def data(self, path, params=None, timeout=None):
        return self.get(path, params, timeout).get("data")

    def _unreachable(self, exc):
        reason = getattr(exc, "reason", exc)
        return PeriscopeError(
            BRIDGE_UNREACHABLE,
            "Cannot reach PERISCOPE inside Fusion at {0}.".format(self.base),
            detail="{0}: {1}".format(type(exc).__name__, reason),
        )

    # -- diagnostics -------------------------------------------------------

    def port_open(self):
        """Cheap liveness probe used by fusion_health so it can answer fast."""
        probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            probe.settimeout(CONNECT_PROBE_TIMEOUT_S)
            return probe.connect_ex((self.host, self.port)) == 0
        except OSError:
            return False
        finally:
            probe.close()

    def describe(self):
        return {
            "url": self.base,
            "config_file": self.config_path,
            "token_file": self.config.get(cfg_mod.K_TOKEN_FILE),
            "token_loaded": bool(self._token),
            "bridge_timeout_s": self.bridge_timeout,
            "http_timeout_s": self.http_timeout,
        }


def _sibling_token_path():
    """The token beside the installed add-in -- the PRIMARY token location.

    Mirrors the add-in's own resolution (see periscope_bridge/addin.py):
    on this machine agent sessions can run with a virtualised %LOCALAPPDATA%,
    so the one path every process demonstrably shares is the AddIns folder
    Fusion loads the add-in from. Order: PERISCOPE_TOKEN env, sibling,
    configured file. The env override must stay first for test isolation.
    """
    if sys.platform == "win32":
        base = os.path.join(
            os.environ.get("APPDATA", ""), "Autodesk", "Autodesk Fusion 360", "API", "AddIns"
        )
    elif sys.platform == "darwin":
        base = os.path.expanduser(
            "~/Library/Application Support/Autodesk/Autodesk Fusion 360/API/AddIns"
        )
    else:
        return None
    return os.path.join(base, "Periscope", "token")


def resolve_token(config):
    """Resolve the shared bridge token in the same order as the add-in."""
    env_token = os.environ.get("PERISCOPE_TOKEN")
    if env_token and env_token.strip():
        return env_token.strip()
    sibling = _sibling_token_path()
    if sibling:
        try:
            with open(sibling, "r", encoding="utf-8") as fh:
                token = fh.read().strip()
            if token:
                return token
        except OSError:
            pass
    return cfg_mod.read_token(config)


def _read_error_body(exc):
    try:
        return json.loads(exc.read().decode("utf-8"))
    except Exception:  # noqa: BLE001
        return {}


def _from_http_error(exc, payload):
    error = payload.get("error") or {}
    code = error.get("code")
    if code:
        return PeriscopeError(
            code,
            error.get("message", "The bridge reported an error."),
            fix=error.get("fix"),
            detail=error.get("detail"),
        )
    return PeriscopeError(
        INTERNAL,
        "The PERISCOPE bridge returned HTTP {0}.".format(exc.code),
        detail=str(payload)[:400] or exc.reason,
    )
