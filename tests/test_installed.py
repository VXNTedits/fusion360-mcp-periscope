"""Load the INSTALLED add-in, not the repo copy.

`install.py` mirrors the add-in and the extractor into Fusion's AddIns
directory. That copy is what Fusion actually runs, and a mirror step that
silently dropped a module would produce a Run that does nothing -- discoverable
only by asking the user to click Run and watching it fail.

Skips cleanly when nothing is installed, so the suite still runs on a fresh
checkout.

Worth running this file under Fusion's own interpreter as well as the venv:

    "%LOCALAPPDATA%\\Autodesk\\webdeploy\\production\\<hash>\\Python\\python.exe" \\
        -m pytest tests/test_installed.py

That is the exact 3.14.0 build the add-in will execute in, so it catches any
syntax or stdlib difference the venv would not. (pytest may not be present
there; `install/verify.py` against `tests/fake_bridge_server.py` covers the same
ground if so.)
"""

import importlib.util
import json
import os
import socket
import sys
import types
import urllib.request

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fakefusion  # noqa: E402

if sys.platform == "win32":
    ADDIN = os.path.join(
        os.environ.get("APPDATA", ""), "Autodesk", "Autodesk Fusion 360",
        "API", "AddIns", "Periscope",
    )
else:
    ADDIN = os.path.expanduser(
        "~/Library/Application Support/Autodesk/Autodesk Fusion 360/API/AddIns/Periscope"
    )

pytestmark = pytest.mark.skipif(
    not os.path.isdir(ADDIN),
    reason="PERISCOPE is not installed; run install/install.py first",
)

TOKEN = "installed-check-token"


def free_port():
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()
    return port


@pytest.fixture
def installed(tmp_path, monkeypatch):
    port = free_port()
    (tmp_path / "token").write_text(TOKEN, encoding="utf-8")
    (tmp_path / "config.json").write_text(json.dumps({
        "config_version": 1, "host": "127.0.0.1", "port": port,
        "token_file": str(tmp_path / "token"),
        "request_timeout_s": 5.0, "log_dir": str(tmp_path / "logs"),
    }), encoding="utf-8")
    monkeypatch.setenv("PERISCOPE_HOME", str(tmp_path))
    monkeypatch.delenv("PERISCOPE_PORT", raising=False)
    # Isolate this fixture from the real sibling token beside the installed
    # add-in. The environment override is intentionally first in production and
    # is the documented test-isolation path.
    monkeypatch.setenv("PERISCOPE_TOKEN", TOKEN)

    app, _ = fakefusion.build_scenario()
    adsk = types.ModuleType("adsk")
    core = types.ModuleType("adsk.core")
    core.Application = type("Application", (), {"get": staticmethod(lambda: app)})
    core.CustomEventHandler = fakefusion.CustomEventHandler
    adsk.core = core
    adsk.fusion = types.ModuleType("adsk.fusion")
    for name, module in (("adsk", adsk), ("adsk.core", core), ("adsk.fusion", adsk.fusion)):
        monkeypatch.setitem(sys.modules, name, module)

    for name in list(sys.modules):
        if name.split(".")[0] in ("Periscope", "periscope_bridge", "periscope_extract"):
            sys.modules.pop(name, None)

    spec = importlib.util.spec_from_file_location(
        "Periscope", os.path.join(ADDIN, "Periscope.py"), submodule_search_locations=[ADDIN]
    )
    entry = importlib.util.module_from_spec(spec)
    sys.modules["Periscope"] = entry
    spec.loader.exec_module(entry)

    yield types.SimpleNamespace(entry=entry, port=port, app=app)
    try:
        entry.stop({})
    except Exception:  # noqa: BLE001
        pass
    app.shutdown()


def get(port, path):
    request = urllib.request.Request("http://127.0.0.1:{0}{1}".format(port, path))
    request.add_header("Authorization", "Bearer " + TOKEN)
    with urllib.request.urlopen(request, timeout=15) as response:
        return json.loads(response.read().decode("utf-8"))


def test_the_installed_copy_is_complete():
    """A missing module here means Run does nothing and only the user finds out."""
    for relative in (
        "Periscope.py", "Periscope.manifest",
        "periscope_bridge/addin.py", "periscope_bridge/httpd.py",
        "periscope_bridge/marshal.py", "periscope_bridge/executor.py",
        "periscope_bridge/ops.py", "periscope_bridge/config.py",
        "periscope_bridge/errors.py", "periscope_bridge/logsetup.py",
        "periscope_extract/__init__.py", "periscope_extract/constraints.py",
        "periscope_extract/joints.py", "periscope_extract/groups.py",
        "periscope_extract/timeline.py", "periscope_extract/probe.py",
        "periscope_extract/measurement.py", "periscope_extract/geometry.py",
    ):
        assert os.path.exists(os.path.join(ADDIN, *relative.split("/"))), relative


def test_the_manifest_is_valid_and_matches_the_folder_name():
    """Fusion requires folder, entry .py and .manifest to share a base name."""
    with open(os.path.join(ADDIN, "Periscope.manifest"), "r", encoding="utf-8") as fh:
        manifest = json.load(fh)
    assert manifest["type"] == "addin"
    assert manifest["autodeskProduct"] == "Fusion"
    # description is an object keyed by locale, not a string -- matching the
    # template Fusion itself ships.
    assert isinstance(manifest["description"], dict)
    assert os.path.basename(ADDIN) == "Periscope"
    assert os.path.exists(os.path.join(ADDIN, "Periscope.py"))


def test_the_installed_addin_runs_and_serves(installed):
    installed.entry.run({"IsApplicationStartup": False})
    payload = get(installed.port, "/health")
    assert payload["ok"] is True
    assert payload["data"]["extractor_loaded"] is True
    assert payload["data"]["fusion_responsive"] is True


def test_the_installed_addin_answers_the_diagnostic_question(installed):
    installed.entry.run({})
    payload = get(installed.port, "/constraints")
    unhealthy = payload["data"]["unhealthy"]
    assert [u["name"] for u in unhealthy] == ["Align1"]
    assert "conflicts with previous selections" in unhealthy[0]["message"]
    assert payload["data"]["coverage"]["supported"] is True
