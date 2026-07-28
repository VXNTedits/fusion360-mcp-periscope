"""Run the real bridge against fake Fusion, on the real configured port.

    python tests/fake_bridge_server.py

Lets `install/verify.py`, curl, and even a Claude client be exercised end to end
with no Fusion running -- useful for validating the verification tooling itself,
and for demoing the MCP surface. Ctrl-C to stop.

This is a development tool. It serves the fixture design from tests/fakefusion.py,
not a real one.
"""

import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "extractor"))
sys.path.insert(0, os.path.join(ROOT, "addin", "Periscope"))
sys.path.insert(0, os.path.join(ROOT, "server"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fakefusion  # noqa: E402
from periscope_bridge import executor, httpd, marshal, ops  # noqa: E402
from periscope_mcp import config as cfg_mod  # noqa: E402


class _FakeAdskCore:
    CustomEventHandler = fakefusion.CustomEventHandler


def main():
    config, config_path = cfg_mod.load_config()
    token = cfg_mod.read_token(config)
    if not token:
        raise SystemExit(
            "No PERISCOPE token found (%s). Run install/install.py first."
            % config.get(cfg_mod.K_TOKEN_FILE)
        )
    host = config.get(cfg_mod.K_HOST, "127.0.0.1")
    port = int(config.get(cfg_mod.K_PORT, 8735))

    app, _ = fakefusion.build_scenario()
    version_info = {
        "addin_version": "FAKE-for-testing",
        "fusion_version": app.version,
        "python_version_full": sys.version.replace("\n", " "),
    }
    operations = ops.Ops(_FakeAdskCore(), None, app, version_info)
    marshaller = marshal.Marshaller(_FakeAdskCore(), app, operations.registry(), timeout_s=10.0)
    marshaller.start()

    started = time.time()

    def describe():
        return {
            "url": "http://{0}:{1}".format(host, port),
            "uptime_s": round(time.time() - started, 1),
            "log_file": None,
            "config_file": config_path,
            "token_configured": True,
            "listener_alive": True,
            "requests": marshaller.stats(),
            "NOTE": "FAKE FUSION -- this is tests/fakefusion.py, not a real design",
        }

    listener = httpd.Listener(
        host, port, executor.make_executor(marshaller, describe, version_info, 10.0),
        lambda: token, ops.ROUTES,
    )
    listener.start()

    print("Fake PERISCOPE bridge on http://%s:%d" % (host, port))
    print("Serving the fixture design from tests/fakefusion.py. Ctrl-C to stop.")
    print("  document: PeriscopeTest v3  (2 rigid groups, 1 joint, 1 errored constraint)")
    try:
        while True:
            time.sleep(0.5)
    except KeyboardInterrupt:
        print("\nstopping...")
    finally:
        listener.stop()
        marshaller.stop()
        app.shutdown()


if __name__ == "__main__":
    main()
