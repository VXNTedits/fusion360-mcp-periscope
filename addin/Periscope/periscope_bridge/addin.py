"""PERISCOPE add-in lifecycle.

Everything here runs on Fusion's main thread (Fusion calls `run`/`stop` there).
The one job of this module is to bring up three things in an order that can be
unwound cleanly, and to survive every partial failure:

    logging  ->  marshaller (CustomEvent)  ->  HTTP listener

If the listener cannot bind, the marshaller is torn down again rather than
leaving a half-live add-in. If the extractor is broken, everything else still
comes up so `/health` can explain why.

Standard library only.
"""

import os
import platform
import sys
import threading
import time
import traceback

from . import config as cfg_mod
from . import errors
from . import executor as executor_mod
from . import httpd
from . import logsetup
from . import marshal as marshal_mod
from . import ops as ops_mod

__version__ = "1.1.0"

_STATE_LOCK = threading.Lock()
_STATE = None


class _State:
    def __init__(self):
        self.config = None
        self.config_path = None
        self.token = None
        self.marshaller = None
        self.listener = None
        self.ops = None
        self.started_at = None
        self.log_path = None


def start(context=None):
    """Called from Periscope.py's run(). Idempotent."""
    with _STATE_LOCK:
        if _STATE is not None:
            # Fusion caches add-in modules across a Stop/Run cycle, so module
            # state can outlive a stop that failed halfway. Unwind first.
            _stop_locked(reason="restart")
        return _start_locked(context)


def stop(context=None):
    """Called from Periscope.py's stop(). Idempotent and must not raise."""
    with _STATE_LOCK:
        stopped = _stop_locked(reason="stop", context=context)
    _purge_modules()
    return stopped


def _purge_modules():
    """Drop our own modules from sys.modules so the next Run imports fresh code.

    Fusion purges the entry module and anything it imported *relatively*, but
    `periscope_extract` is imported by absolute name (it must also work from a
    standalone script) and would otherwise survive a Stop/Run with stale code.
    Doing this explicitly makes the reload behaviour ours rather than Fusion's.
    """
    roots = ("periscope_extract", "periscope_bridge")
    stale = [
        name for name in list(sys.modules)
        if any(root in name.split(".") for root in roots)
    ]
    for name in stale:
        # Dropping a module that is still executing is safe: the running frame
        # holds its own reference, and only the *next* import is affected.
        sys.modules.pop(name, None)


def is_running():
    return _STATE is not None


# -- internals ------------------------------------------------------------


def _start_locked(context=None):
    global _STATE

    config, config_path = cfg_mod.load_config()
    log_dir = config.get(cfg_mod.K_LOG_DIR) or os.path.join(cfg_mod.periscope_home(), "logs")
    log_path = logsetup.configure(log_dir, config.get(cfg_mod.K_LOG_LEVEL, "INFO"))
    log = logsetup.get("addin")

    log.info("=" * 68)
    log.info("PERISCOPE add-in %s starting", __version__)
    # R3: never assume the embedded interpreter's version; record what it is.
    log.info("embedded python: %s", sys.version.replace("\n", " "))
    log.info("platform: %s / %s", platform.platform(), platform.machine())
    log.info("config: %s", config_path or "(defaults; no config.json found)")
    # `context` is a dict on the Python side despite Autodesk's template
    # annotating it as str. IsApplicationStartup distinguishes "Fusion just
    # launched and auto-ran us" from "the user clicked Run".
    if isinstance(context, dict):
        log.info("run context: %s", {k: context.get(k) for k in sorted(context)})

    state = _State()
    state.config = config
    state.config_path = config_path
    state.log_path = log_path
    state.started_at = time.time()

    state.token, token_reason = read_token(config)
    if not state.token:
        # Not fatal at load time -- the add-in comes up and every request gets a
        # clean auth_failed telling the user how to fix it. That is far easier
        # to diagnose than an add-in that silently refuses to start.
        #
        # Log the real reason, not a guess: "missing" and "unreadable" need
        # different fixes, and an earlier version reported the former for both.
        log.error("no token available: %s", token_reason)
        log.error("diagnostics: %s", cfg_mod.diagnose())

    import adsk.core  # noqa: PLC0415 - only importable inside Fusion
    import adsk.fusion  # noqa: PLC0415

    app = adsk.core.Application.get()
    if app is None:
        raise RuntimeError("adsk.core.Application.get() returned None")

    version_info = _version_info(app, config, state)

    state.ops = ops_mod.Ops(
        adsk.core,
        adsk.fusion,
        app,
        version_info,
        dev_mode=bool(config.get("dev_mode", False)),
        extractor_path=config.get("extractor_path"),
    )

    timeout_s = float(config.get(cfg_mod.K_TIMEOUT, cfg_mod.DEFAULT_REQUEST_TIMEOUT_S))
    state.marshaller = marshal_mod.Marshaller(
        adsk.core, app, state.ops.registry(), timeout_s=timeout_s
    )
    state.marshaller.start()

    host = config.get(cfg_mod.K_HOST, cfg_mod.DEFAULT_HOST)
    port = int(config.get(cfg_mod.K_PORT, cfg_mod.DEFAULT_PORT))
    if host not in ("127.0.0.1", "localhost", "::1"):
        # Hard constraint: a local CAD introspection endpoint must not be
        # network-reachable. Refuse rather than honour a misconfiguration.
        state.marshaller.stop()
        raise RuntimeError(
            "PERISCOPE refuses to bind {0}: loopback only (127.0.0.1).".format(host)
        )

    if not httpd.port_is_free(host, port):
        log.warning("something is already listening on %s:%s - bind will likely fail", host, port)

    executor = executor_mod.make_executor(
        state.marshaller,
        lambda: executor_mod.bridge_facts(config, state),
        version_info,
        timeout_s=timeout_s,
    )
    state.listener = httpd.Listener(host, port, executor, _token_provider(state), ops_mod.ROUTES)
    try:
        state.listener.start()
    except errors.BridgeError as exc:
        log.error("listener failed to start: %s | %s", exc.message, exc.detail)
        state.marshaller.stop()
        raise

    _STATE = state
    log.info(
        "PERISCOPE ready: http://%s:%s  (timeout %.1fs, dev_mode=%s, log=%s)",
        host, port, timeout_s, config.get("dev_mode", False), log_path,
    )
    return {
        "url": "http://{0}:{1}".format(host, port),
        "log": log_path,
        "config": config_path,
        "version": __version__,
    }


def _stop_locked(reason="stop", context=None):
    global _STATE
    state = _STATE
    _STATE = None
    if state is None:
        return False
    log = logsetup.get("addin")
    if isinstance(context, dict) and context.get("IsApplicationClosing"):
        reason = "Fusion closing"
    log.info("PERISCOPE stopping (%s)", reason)
    # Listener first: stop accepting work before removing the machinery that
    # services it, so no request can find a half-dismantled bridge.
    if state.listener is not None:
        try:
            state.listener.stop()
        except Exception:  # noqa: BLE001
            log.exception("listener shutdown failed")
    if state.marshaller is not None:
        try:
            state.marshaller.stop()
        except Exception:  # noqa: BLE001
            log.exception("marshaller shutdown failed")
    log.info("PERISCOPE stopped")
    logsetup.shutdown()
    return True


def _sibling_token_path():
    """<AddIns>\\Periscope\\token -- the PRIMARY token location.

    Live finding (2026-07-27/28): on this machine, agent sessions can run with
    a virtualised %LOCALAPPDATA% -- files written there from a sandboxed shell
    are never seen by Fusion, and reads from the sandbox return stale overlay
    copies. Two orchestrators each ended up with a different token and neither
    could see the other's. The AddIns folder is the one path every actor
    demonstrably shares (Fusion imports our code from it on every load), so the
    token that lives beside the code is authoritative. The configured
    %LOCALAPPDATA% token remains as a fallback for installs where no sibling
    exists.
    """
    return os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "token")


def read_token(config):
    """Token resolution: PERISCOPE_TOKEN env, then the sibling, then the config.

    The env override must stay first -- the test harness depends on it to keep
    real tokens out of test runs.
    """
    env_token = os.environ.get("PERISCOPE_TOKEN")
    if env_token and env_token.strip():
        return env_token.strip(), None
    try:
        with open(_sibling_token_path(), "r", encoding="utf-8") as fh:
            sibling = fh.read().strip()
        if sibling:
            return sibling, None
    except OSError:
        pass
    return cfg_mod.read_token_with_reason(config)


def _token_provider(state):
    """Supply the bearer token, re-reading from disk when we do not have one.

    Reading once at start-up meant a token that only became readable *after*
    the add-in loaded -- installed later, or briefly locked by a scanner --
    left the bridge permanently returning auth_failed until someone stopped and
    ran it again. Re-reading only on the miss path keeps the hot path free of
    file I/O while making that recoverable without a restart.
    """

    def provide():
        if state.token:
            return state.token
        token, reason = read_token(state.config)
        if token:
            state.token = token
            logsetup.get("addin").info("token became readable; authorisation is now active")
        else:
            logsetup.get("addin").debug("token still unavailable: %s", reason)
        return token

    return provide


def _version_info(app, config, state):
    info = {
        "addin_version": __version__,
        "python_version": sys.version.split()[0],
        "python_version_full": sys.version.replace("\n", " "),
        "platform": platform.platform(),
        "config_version": config.get(cfg_mod.K_VERSION),
    }
    try:
        info["fusion_version"] = app.version
    except Exception:  # noqa: BLE001
        info["fusion_version"] = None
    return info


def format_startup_error(exc):
    """A message worth showing a human who just clicked Run."""
    if isinstance(exc, errors.BridgeError):
        parts = [exc.message]
        if exc.fix:
            parts.append(exc.fix)
        if exc.detail:
            parts.append(exc.detail)
        return "\n\n".join(parts)
    return "{0}: {1}\n\n{2}".format(type(exc).__name__, exc, traceback.format_exc())
