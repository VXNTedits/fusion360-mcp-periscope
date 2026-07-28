"""Turns an HTTP route into a main-thread call, with `/health` as the exception.

Every operation except health is a straight marshal onto Fusion's main thread.
Health is special and deliberately so: a health check that hangs whenever Fusion
is busy is worse than useless, because "is Fusion busy?" is exactly the question
it exists to answer. So the bridge-level facts are gathered off-thread -- no
adsk calls -- and the Fusion-level facts are attempted with a short budget. The
result always comes back; what varies is how much of it is populated.

Lives in its own module so the add-in and the test harness share one
implementation of that behaviour rather than two that drift.
"""

import time

from . import errors

# Health must answer fast even when the main thread is stalled, so it gets its
# own short budget rather than the full per-request timeout.
HEALTH_BUDGET_S = 3.0


def make_executor(marshaller, describe, version_info, timeout_s=10.0):
    """`describe` is a zero-arg callable returning the bridge-level facts dict."""

    def executor(op, params):
        if op == "health":
            return _health(marshaller, describe, version_info, params, timeout_s)
        return marshaller.submit(op, params)

    return executor


def _health(marshaller, describe, version_info, params, timeout_s):
    payload = dict(version_info)
    try:
        payload["bridge"] = describe()
    except Exception as exc:  # noqa: BLE001
        payload["bridge"] = {"error": "{0}: {1}".format(type(exc).__name__, exc)}

    budget = min(HEALTH_BUDGET_S, float(timeout_s))
    try:
        fusion_side, timings = marshaller.submit("health", params, timeout_s=budget)
    except errors.BridgeError as exc:
        payload["fusion_responsive"] = False
        payload["fusion_state"] = exc.to_dict()
        return payload, {"health_probe_s": budget}
    payload["fusion_responsive"] = True
    payload.update(fusion_side)
    return payload, timings


def bridge_facts(config, state):
    """The off-thread half of the health answer. Must touch no adsk API."""
    from . import config as cfg_mod

    facts = {
        "url": "http://{0}:{1}".format(
            config.get(cfg_mod.K_HOST), config.get(cfg_mod.K_PORT)
        ),
        "uptime_s": round(time.time() - state.started_at, 1) if state.started_at else None,
        "log_file": state.log_path,
        "config_file": state.config_path,
        "token_configured": bool(state.token),
        "listener_alive": state.listener.is_alive() if state.listener else False,
        "requests": state.marshaller.stats() if state.marshaller else None,
    }
    if state.config_path is None or not state.token:
        # A half-configured install has to be diagnosable from outside, with
        # the real errors rather than an inference about them.
        try:
            facts["diagnostics"] = cfg_mod.diagnose()
        except Exception as exc:  # noqa: BLE001
            facts["diagnostics"] = {"error": "{0}: {1}".format(type(exc).__name__, exc)}
    return facts
