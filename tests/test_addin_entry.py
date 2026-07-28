"""Load the add-in the way Fusion loads it, with a stub `adsk`.

This is the test that covers the failure a user would hit first and hardest:
click Run, and nothing happens. It exercises the genuine `Periscope.py` entry
point through the genuine lifecycle -- config, logging, CustomEvent
registration, socket bind, Stop/Run cycles -- with only `adsk` faked.

Fusion imports an add-in folder as a package (which is why Autodesk's template
can write `from . import commands`), so that loading style is reproduced here
via `spec_from_file_location` with `submodule_search_locations`.
"""

import importlib.util
import json
import os
import socket
import sys
import types
import urllib.request

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ADDIN_DIR = os.path.join(ROOT, "addin", "Periscope")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fakefusion  # noqa: E402


def free_port():
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()
    return port


def install_fake_adsk(app):
    """Put a minimal `adsk.core` / `adsk.fusion` on sys.modules."""
    adsk = types.ModuleType("adsk")
    core = types.ModuleType("adsk.core")
    fusion = types.ModuleType("adsk.fusion")

    class Application:
        @staticmethod
        def get():
            return app

    core.Application = Application
    core.CustomEventHandler = fakefusion.CustomEventHandler
    adsk.core = core
    adsk.fusion = fusion
    sys.modules["adsk"] = adsk
    sys.modules["adsk.core"] = core
    sys.modules["adsk.fusion"] = fusion
    return adsk


def load_entry():
    """Import Periscope.py exactly as a package entry, as Fusion does."""
    for name in list(sys.modules):
        if name.split(".")[0] in ("Periscope", "periscope_bridge", "periscope_extract"):
            sys.modules.pop(name, None)
    spec = importlib.util.spec_from_file_location(
        "Periscope",
        os.path.join(ADDIN_DIR, "Periscope.py"),
        submodule_search_locations=[ADDIN_DIR],
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules["Periscope"] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def env(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    token = "entry-test-token"
    (home / "token").write_text(token, encoding="utf-8")
    port = free_port()
    (home / "config.json").write_text(json.dumps({
        "config_version": 1,
        "host": "127.0.0.1",
        "port": port,
        "token_file": str(home / "token"),
        "request_timeout_s": 3.0,
        "log_dir": str(home / "logs"),
        "log_level": "DEBUG",
    }), encoding="utf-8")
    monkeypatch.setenv("PERISCOPE_HOME", str(home))
    monkeypatch.delenv("PERISCOPE_PORT", raising=False)
    monkeypatch.delenv("PERISCOPE_TOKEN", raising=False)
    sys.path.insert(0, os.path.join(ROOT, "extractor"))

    app, _ = fakefusion.build_scenario()
    install_fake_adsk(app)
    yield types.SimpleNamespace(home=home, port=port, token=token, app=app)
    app.shutdown()


def fetch(port, token, path="/health"):
    request = urllib.request.Request("http://127.0.0.1:{0}{1}".format(port, path))
    request.add_header("Authorization", "Bearer " + token)
    with urllib.request.urlopen(request, timeout=10) as response:
        return json.loads(response.read().decode("utf-8"))


# -- the first click ---------------------------------------------------------


def test_run_brings_the_bridge_up(env):
    """`run(context)` is the entry point Fusion calls when the user clicks Run."""
    entry = load_entry()
    entry.run({"IsApplicationStartup": False})
    try:
        payload = fetch(env.port, env.token)
        assert payload["ok"] is True
        assert payload["data"]["fusion_responsive"] is True
        assert payload["data"]["addin_version"]
    finally:
        entry.stop({"IsApplicationClosing": False})


def test_relative_import_style_resolves(env):
    """If Fusion's package context were lost, `from .periscope_bridge import ...`
    would raise ImportError and Run would silently do nothing."""
    entry = load_entry()
    bridge = entry._bridge()
    assert hasattr(bridge, "start") and hasattr(bridge, "stop")


def test_startup_logs_the_embedded_python_version(env):
    """Spec R3: never assume the interpreter version -- record what it is."""
    entry = load_entry()
    entry.run({"IsApplicationStartup": True})
    try:
        log = (env.home / "logs" / "addin.log").read_text(encoding="utf-8")
        assert "embedded python:" in log
        assert "IsApplicationStartup" in log
        assert "PERISCOPE ready" in log
    finally:
        entry.stop({"IsApplicationClosing": False})


def test_stop_releases_the_port_so_run_can_follow(env):
    """The Stop/Run cycle users will do repeatedly. allow_reuse_address is off,
    so a leaked socket turns into a hard bind failure the second time."""
    entry = load_entry()
    for _ in range(3):
        entry.run({})
        assert fetch(env.port, env.token)["ok"] is True
        entry.stop({})
    entry.run({})
    try:
        assert fetch(env.port, env.token)["ok"] is True
    finally:
        entry.stop({})


def test_run_twice_without_stop_is_idempotent(env):
    entry = load_entry()
    entry.run({})
    entry.run({})
    try:
        assert fetch(env.port, env.token)["ok"] is True
    finally:
        entry.stop({})


def test_stop_without_run_is_harmless(env):
    entry = load_entry()
    entry.stop({})  # must not raise


def test_stop_purges_modules_so_the_next_run_gets_fresh_code(env):
    entry = load_entry()
    entry.run({})
    assert "periscope_extract" in sys.modules
    assert "Periscope.periscope_bridge" in sys.modules
    entry.stop({})
    # Fusion only purges modules imported *relatively* from the entry point;
    # the extractor is imported by absolute name and would otherwise survive a
    # Stop/Run with stale code.
    assert "periscope_extract" not in sys.modules
    assert not any("periscope_bridge" in name.split(".") for name in sys.modules)


# -- degraded installs -------------------------------------------------------


def test_a_missing_token_still_starts_and_says_why(env):
    """Refusing to start would leave the user with a dead port and no
    explanation. Starting and returning auth_failed is diagnosable."""
    os.remove(env.home / "token")
    entry = load_entry()
    entry.run({})
    try:
        request = urllib.request.Request("http://127.0.0.1:{0}/health".format(env.port))
        request.add_header("Authorization", "Bearer anything")
        try:
            urllib.request.urlopen(request, timeout=10)
            raise AssertionError("expected 401")
        except urllib.error.HTTPError as exc:
            assert exc.code == 401
            payload = json.loads(exc.read().decode("utf-8"))
            assert payload["error"]["code"] == "auth_failed"
        log = (env.home / "logs" / "addin.log").read_text(encoding="utf-8")
        assert "no token available" in log

        # The token provider retries only while the cached token is absent, so
        # a host-side install can recover a running add-in without Stop/Run.
        (env.home / "token").write_text(env.token, encoding="utf-8")
        payload = fetch(env.port, env.token)
        assert payload["ok"] is True
        assert payload["data"]["fusion_responsive"] is True
    finally:
        entry.stop({})


def test_a_broken_extractor_does_not_stop_the_addin_loading(env, monkeypatch):
    """A design with one broken thing must stay inspectable; so must an install
    with one broken module. /health has to survive to explain the failure."""
    import builtins

    real_import = builtins.__import__

    def sabotage(name, *args, **kwargs):
        if name == "periscope_extract":
            raise ImportError("simulated broken extractor")
        return real_import(name, *args, **kwargs)

    entry = load_entry()
    monkeypatch.setattr(builtins, "__import__", sabotage)
    entry.run({})
    monkeypatch.undo()
    try:
        payload = fetch(env.port, env.token)
        data = payload["data"]
        assert data["extractor_loaded"] is False
        assert "simulated broken extractor" in data["extractor_error"]
    finally:
        entry.stop({})


def test_a_non_loopback_host_is_refused(env):
    """Hard constraint: a local CAD introspection endpoint must never be
    network-reachable. Honouring a misconfiguration would be the wrong default."""
    config = json.loads((env.home / "config.json").read_text(encoding="utf-8"))
    config["host"] = "0.0.0.0"
    (env.home / "config.json").write_text(json.dumps(config), encoding="utf-8")

    entry = load_entry()
    from periscope_bridge import addin as addin_mod

    with pytest.raises(RuntimeError) as caught:
        addin_mod.start({})
    assert "loopback only" in str(caught.value)
    assert not addin_mod.is_running()
