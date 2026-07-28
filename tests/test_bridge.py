"""Bridge plumbing tests: the real add-in HTTP + CustomEvent code, no Fusion.

`marshal.Marshaller` takes the adsk module and the Application as constructor
arguments precisely so this is possible. The fake Application simulates Fusion's
main thread with a single pump thread and can be told to stall, which is how the
`fusion_busy` path gets tested without opening a modal dialog in Fusion.

What this covers: auth (including the browser rejection), the error envelope and
its HTTP status codes, main-thread marshaling, timeout behaviour, clean
shutdown, and the read-only posture (no POST surface). What it cannot cover is
whether Fusion's real CustomEvent fires under a modal dialog -- that is R7, and
it is answered live.
"""

import json
import os
import socket
import sys
import threading
import time
import urllib.error
import urllib.request

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "extractor"))
sys.path.insert(0, os.path.join(ROOT, "addin", "Periscope"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fakefusion  # noqa: E402
from periscope_bridge import errors, executor, httpd, marshal, ops  # noqa: E402

TOKEN = "test-token-do-not-ship"


def free_port():
    """Let the OS pick, so concurrent harnesses never collide."""
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()
    return port


class Harness:
    """Boots the real bridge against the fake Fusion, on a scratch port.

    Uses the same `executor.make_executor` the add-in uses, so the /health
    degradation behaviour under test is the shipped behaviour and not a
    test-only reimplementation of it.
    """

    def __init__(self, timeout_s=2.0):
        self.app, self.design = fakefusion.build_scenario()
        self.port = free_port()
        self.started_at = time.time()
        self.ops = ops.Ops(
            adsk_core=_FakeAdskCore(),
            adsk_fusion=None,
            app=self.app,
            version_info={"addin_version": "test", "fusion_version": self.app.version},
        )
        self.marshaller = marshal.Marshaller(
            _FakeAdskCore(), self.app, self.ops.registry(), timeout_s=timeout_s
        )
        self.marshaller.start()
        self._executor = executor.make_executor(
            self.marshaller, self._describe,
            {"addin_version": "test", "fusion_version": self.app.version},
            timeout_s=timeout_s,
        )
        self.listener = httpd.Listener(
            "127.0.0.1", self.port, self._executor, lambda: TOKEN, ops.ROUTES
        )
        self.listener.start()

    def _describe(self):
        return {
            "url": "http://127.0.0.1:{0}".format(self.port),
            "uptime_s": round(time.time() - self.started_at, 1),
            "log_file": None,
            "config_file": None,
            "token_configured": True,
            "listener_alive": self.listener.is_alive() if self.listener else False,
            "requests": self.marshaller.stats(),
        }

    def close(self):
        self.listener.stop()
        self.marshaller.stop()
        self.app.shutdown()

    def url(self, path):
        return "http://127.0.0.1:{0}{1}".format(self.port, path)


class _FakeAdskCore:
    """Only the two names the marshaller touches."""

    CustomEventHandler = fakefusion.CustomEventHandler


@pytest.fixture(scope="module")
def bridge():
    harness = Harness()
    yield harness
    harness.close()


def fetch(harness, path, token=TOKEN, headers=None, timeout=10):
    request = urllib.request.Request(harness.url(path))
    if token is not None:
        request.add_header("Authorization", "Bearer " + token)
    for key, value in (headers or {}).items():
        request.add_header(key, value)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


# -- auth --------------------------------------------------------------------


def test_no_token_is_rejected(bridge):
    status, payload = fetch(bridge, "/health", token=None)
    assert status == 401
    assert payload["error"]["code"] == errors.AUTH_FAILED
    assert "install" in payload["error"]["fix"]


def test_wrong_token_is_rejected(bridge):
    status, payload = fetch(bridge, "/health", token="not-the-token")
    assert status == 401
    assert payload["error"]["code"] == errors.AUTH_FAILED


def test_health_requires_auth_too(bridge):
    """Every endpoint including /health, per the spec's security section."""
    status, _ = fetch(bridge, "/health", token=None)
    assert status == 401


def test_browser_origin_is_refused_even_with_a_valid_token(bridge):
    status, payload = fetch(bridge, "/health", headers={"Origin": "https://evil.example"})
    assert status == 401
    assert "browser Origin" in payload["error"]["message"]


def test_foreign_host_header_is_refused(bridge):
    """The DNS-rebinding case: a valid token presented to a rebound hostname."""
    status, payload = fetch(bridge, "/health", headers={"Host": "attacker.example"})
    assert status == 401
    assert "localhost" in payload["error"]["message"]


# -- read-only posture -------------------------------------------------------


def test_there_is_no_post_surface(bridge):
    request = urllib.request.Request(bridge.url("/joints"), data=b"{}", method="POST")
    request.add_header("Authorization", "Bearer " + TOKEN)
    try:
        urllib.request.urlopen(request, timeout=5)
        raise AssertionError("POST should not be accepted")
    except urllib.error.HTTPError as exc:
        assert exc.code == 405
        payload = json.loads(exc.read().decode("utf-8"))
        assert "read-only" in payload["error"]["message"]


def test_unknown_route_lists_the_known_ones(bridge):
    status, payload = fetch(bridge, "/delete_everything")
    assert status == 404
    assert payload["error"]["code"] == errors.NOT_FOUND
    assert "/joints" in payload["error"]["fix"]


# -- the happy paths ---------------------------------------------------------


def test_health_answers_with_fusion_facts(bridge):
    status, payload = fetch(bridge, "/health")
    assert status == 200
    assert payload["ok"] is True
    data = payload["data"]
    assert data["fusion_responsive"] is True
    assert data["active_document"] == "PeriscopeTest v3"
    assert data["bridge"]["token_configured"] is True
    assert data["bridge"]["listener_alive"] is True


def test_joints_round_trip_through_the_main_thread(bridge):
    status, payload = fetch(bridge, "/joints")
    assert status == 200
    names = {j.get("name") for j in payload["data"]["joints"]}
    assert "Rev1" in names
    assert payload["timings"]["main_thread_ms"] >= 0


def test_constraints_reach_the_client_with_health(bridge):
    status, payload = fetch(bridge, "/constraints")
    assert status == 200
    unhealthy = payload["data"]["unhealthy"]
    assert [u["name"] for u in unhealthy] == ["Align1"]
    assert "conflicts with previous selections" in unhealthy[0]["message"]


def test_tree_depth_parameter_is_honoured(bridge):
    status, payload = fetch(bridge, "/tree?depth=1")
    assert status == 200
    assert payload["data"]["max_depth"] == 1


def test_bad_integer_parameter_is_a_clean_bad_request(bridge):
    status, payload = fetch(bridge, "/tree?depth=banana")
    assert status == 400
    assert payload["error"]["code"] == errors.BAD_REQUEST
    assert "must be an integer" in payload["error"]["message"]


def test_unknown_document_is_not_found_not_a_crash(bridge):
    status, payload = fetch(bridge, "/joints?document=NoSuchThing")
    assert status == 404
    assert payload["error"]["code"] == errors.NOT_FOUND
    assert "PeriscopeTest v3" in payload["error"]["message"]


def test_every_route_answers(bridge):
    # /measure deliberately has required token arguments; its valid-data path
    # is exercised in the Sprint 2 integration tests.
    for route in sorted(set(ops.ROUTES) - {"/measure"}):
        status, payload = fetch(bridge, route, timeout=20)
        assert status == 200, "{0} returned {1}: {2}".format(route, status, payload)
        assert payload["ok"] is True


def test_measure_without_required_tokens_is_a_clean_bad_request(bridge):
    status, payload = fetch(bridge, "/measure")
    assert status == 400
    assert payload["error"]["code"] == errors.BAD_REQUEST


# -- the busy path -----------------------------------------------------------


def test_a_blocked_main_thread_yields_fusion_busy_not_a_hang():
    """The case users hit constantly: asking a question mid-command."""
    harness = Harness(timeout_s=0.5)
    try:
        harness.app.block(3.0)
        status, payload = fetch(harness, "/joints", timeout=15)
        assert status == 503
        assert payload["error"]["code"] == errors.FUSION_BUSY
        assert "did not respond" in payload["error"]["message"]
        assert "dialog" in payload["error"]["detail"]
    finally:
        harness.close()


def test_health_still_answers_while_fusion_is_blocked():
    """Health must degrade, not fail: 'is Fusion busy?' is the question it answers."""
    harness = Harness(timeout_s=0.5)
    try:
        harness.app.block(3.0)
        status, payload = fetch(harness, "/health", timeout=15)
        assert status == 200
        data = payload["data"]
        assert data["fusion_responsive"] is False
        assert data["fusion_state"]["code"] == errors.FUSION_BUSY
        # Bridge-level facts are gathered off-thread and remain available.
        assert data["bridge"]["listener_alive"] is True
    finally:
        harness.close()


def test_the_bridge_recovers_after_the_block_clears():
    harness = Harness(timeout_s=0.5)
    try:
        harness.app.block(1.0)
        status, _ = fetch(harness, "/session", timeout=15)
        assert status == 503
        time.sleep(1.2)
        status, payload = fetch(harness, "/session", timeout=15)
        assert status == 200
        assert payload["data"]["active_document"] == "PeriscopeTest v3"
    finally:
        harness.close()


# -- lifecycle ---------------------------------------------------------------


def test_stop_then_start_does_not_leak_the_port():
    """Fusion reloads add-ins poorly if sockets leak, and allow_reuse_address is
    off, so a leak turns into a hard bind failure on the next Run."""
    for _ in range(3):
        harness = Harness()
        try:
            status, _ = fetch(harness, "/health")
            assert status == 200
        finally:
            harness.close()


def test_a_second_listener_on_the_same_port_refuses_loudly():
    harness = Harness()
    try:
        second = httpd.Listener(
            "127.0.0.1", harness.port, harness._executor, lambda: TOKEN, ops.ROUTES
        )
        with pytest.raises(errors.BridgeError) as caught:
            second.start()
        assert "could not bind" in caught.value.message
        assert "Another process is already using port" in caught.value.fix
    finally:
        harness.close()


def test_stop_is_safe_when_the_listener_never_started():
    """shutdown() on a server whose serve_forever never ran blocks forever.
    Guarding that is the difference between a clean stop and a hung Fusion."""
    listener = httpd.Listener("127.0.0.1", free_port(), lambda op, p: ({}, {}), lambda: TOKEN, {})
    finished = threading.Event()

    def run():
        listener.stop(timeout=1.0)
        finished.set()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    assert finished.wait(timeout=5.0), "Listener.stop() hung on a never-started server"


def test_false_custom_event_return_can_still_complete():
    """Live Fusion can return False even though it queued and delivers the event."""
    app, _ = fakefusion.build_scenario()
    marshaller = marshal.Marshaller(
        _FakeAdskCore(), app, {"noop": lambda params: {}}, timeout_s=2.0
    )
    marshaller.start()
    fire = app.fireCustomEvent

    def false_after_queueing(event_id, additional_info=""):
        fire(event_id, additional_info)
        return False

    app.fireCustomEvent = false_after_queueing
    try:
        result, _ = marshaller.submit("noop", {})
        assert result == {}
        assert marshaller.stats()["in_flight"] == 0
    finally:
        marshaller.stop()
        app.shutdown()


def test_stop_while_submit_waits_does_not_resurrect_a_request():
    """A submitter queued behind another request must re-check stopped state."""

    class GateLock:
        def __init__(self):
            self.entered = threading.Event()
            self.proceed = threading.Event()

        def acquire(self, timeout=None):
            self.entered.set()
            return self.proceed.wait(timeout)

        def release(self):
            pass

    app, _ = fakefusion.build_scenario()
    marshaller = marshal.Marshaller(
        _FakeAdskCore(), app, {"noop": lambda params: {}}, timeout_s=2.0
    )
    marshaller.start()
    gate = GateLock()
    marshaller._serialise = gate
    outcome = []

    def submit():
        try:
            marshaller.submit("noop", {})
        except errors.BridgeError as exc:
            outcome.append(exc)

    worker = threading.Thread(target=submit, daemon=True)
    worker.start()
    assert gate.entered.wait(timeout=1.0)
    marshaller.stop()
    gate.proceed.set()
    worker.join(timeout=1.0)
    try:
        assert not worker.is_alive()
        assert len(outcome) == 1
        assert outcome[0].code == errors.INTERNAL
        assert "stopped" in outcome[0].message
        assert marshaller.stats()["in_flight"] == 0
    finally:
        app.shutdown()
