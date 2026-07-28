"""Cross-process contract tests.

PERISCOPE is two processes that must agree on three things: how to find the
config, what the routes are called, and what the error codes mean. In a split
like this those drift silently -- the add-in keeps working, the MCP server keeps
working, and only the pair is broken. These tests fail loudly instead.
"""

import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ADDIN = os.path.join(ROOT, "addin", "Periscope")
SERVER = os.path.join(ROOT, "server")

sys.path.insert(0, ADDIN)
sys.path.insert(0, SERVER)

SYNC_BEGIN = "# --- SYNC-BEGIN"
SYNC_END = "# --- SYNC-END"


def _sync_block(path):
    with open(path, "r", encoding="utf-8") as fh:
        text = fh.read()
    start = text.index(SYNC_BEGIN)
    end = text.index(SYNC_END)
    return text[start:end]


def test_config_modules_share_a_byte_identical_block():
    """The add-in cannot import the server's config and vice versa, so the
    resolution logic is duplicated deliberately. Duplicated, not diverged."""
    addin_block = _sync_block(os.path.join(ADDIN, "periscope_bridge", "config.py"))
    server_block = _sync_block(os.path.join(SERVER, "periscope_mcp", "config.py"))
    assert addin_block == server_block, (
        "config.py SYNC blocks have diverged between the add-in and the MCP server"
    )


def test_both_config_modules_resolve_the_same_home(monkeypatch, tmp_path):
    from periscope_bridge import config as addin_config
    from periscope_mcp import config as server_config

    monkeypatch.setenv("PERISCOPE_HOME", str(tmp_path))
    monkeypatch.delenv("PERISCOPE_PORT", raising=False)
    assert addin_config.periscope_home() == server_config.periscope_home()
    assert addin_config.config_path() == server_config.config_path()
    assert addin_config.default_config() == server_config.default_config()


def test_port_override_applies_even_without_a_config_file(monkeypatch, tmp_path):
    """The system with no config.json is exactly the one relying on the env var,
    so an early return that skipped the override made it silently useless."""
    from periscope_bridge import config as addin_config
    from periscope_mcp import config as server_config

    monkeypatch.setenv("PERISCOPE_HOME", str(tmp_path))  # deliberately empty
    monkeypatch.setenv("PERISCOPE_PORT", "19999")
    for module in (addin_config, server_config):
        cfg, source = module.load_config()
        assert source is None, "no config.json should have been found"
        assert cfg[module.K_PORT] == 19999


def test_error_codes_match_across_the_bridge():
    from periscope_bridge import errors as addin_errors
    from periscope_mcp import errors as server_errors

    shared = [
        "FUSION_BUSY", "NO_DOCUMENT", "AUTH_FAILED", "UNSUPPORTED",
        "NOT_FOUND", "AMBIGUOUS_TOKEN", "BAD_REQUEST", "INTERNAL",
    ]
    for name in shared:
        assert getattr(addin_errors, name) == getattr(server_errors, name), name
    # bridge_unreachable only ever originates client-side, but both sides name it.
    assert server_errors.BRIDGE_UNREACHABLE == addin_errors.BRIDGE_UNREACHABLE


def test_every_bridge_route_is_reachable_from_a_tool():
    """A route with no tool is dead code; a tool with no route is a 404 at runtime."""
    from periscope_bridge import ops

    with open(os.path.join(SERVER, "periscope_mcp", "server.py"), "r", encoding="utf-8") as fh:
        server_source = fh.read()
    # Tools reach routes two ways: _call(...) for the plain ones, and
    # bridge().get(...) for fusion_health, which needs the raw envelope.
    called = set(re.findall(r'(?:_call|\.get)\("(/[a-z_]+)"', server_source))
    routes = set(ops.ROUTES)

    # /probe is a diagnostic reached with curl during development and by the
    # dump script; it is deliberately not an MCP tool.
    assert routes - called == {"/probe"}, "routes with no MCP tool: {0}".format(routes - called)
    assert called - routes == set(), "tools calling unknown routes: {0}".format(called - routes)


def test_the_addin_never_imports_a_third_party_package():
    """Fusion updates can repave the embedded interpreter's site-packages, so
    the add-in must run on the standard library alone."""
    allowed = set(sys.stdlib_module_names) | {"adsk", "periscope_bridge", "periscope_extract"}
    offenders = []
    for path in _python_files(ADDIN, os.path.join(ROOT, "extractor")):
        for module in _imported_roots(path):
            if module and module not in allowed:
                offenders.append("{0}: imports {1}".format(path, module))
    assert not offenders, "add-in imports outside the stdlib:\n" + "\n".join(offenders)


def _python_files(*folders):
    for folder in folders:
        for dirpath, _, filenames in os.walk(folder):
            if "__pycache__" in dirpath:
                continue
            for filename in filenames:
                if filename.endswith(".py"):
                    yield os.path.join(dirpath, filename)


def _imported_roots(path):
    """Parse imports properly: a docstring line starting with "from" is prose."""
    import ast

    with open(path, "r", encoding="utf-8") as fh:
        tree = ast.parse(fh.read(), filename=path)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name.split(".")[0]
        elif isinstance(node, ast.ImportFrom):
            if node.level:  # relative import: always our own package
                continue
            yield (node.module or "").split(".")[0]


def test_the_extractor_contains_no_write_calls():
    """Read-only is a property of the code, not a runtime flag. This test is the
    thing that keeps it that way when someone adds a feature in six months."""
    forbidden = re.compile(
        r"\.(deleteMe|setOccurrences|rollTo|reorder|createInput|add|save|saveAs|activate|"
        r"moveToEnd|moveToBeginning|deleteAllAfterMarker|modifyParameters|terminateActiveCommand|"
        r"selectEntity|messageBox|executeTextCommand)\s*\("
    )
    # Our own helpers legitimately have `add`-shaped names on plain Python
    # objects (lists, sets, loggers); only Fusion-object calls matter.
    benign = re.compile(r"(handlers|warnings|_items|sys\.path|\bset\(\)|\blist\(\))")
    offenders = []
    extractor = os.path.join(ROOT, "extractor", "periscope_extract")
    for dirpath, _, filenames in os.walk(extractor):
        if "__pycache__" in dirpath:
            continue
        for filename in filenames:
            if not filename.endswith(".py"):
                continue
            path = os.path.join(dirpath, filename)
            with open(path, "r", encoding="utf-8") as fh:
                for number, line in enumerate(fh, 1):
                    stripped = line.strip()
                    if stripped.startswith("#") or stripped.startswith("*"):
                        continue
                    if forbidden.search(line) and not benign.search(line):
                        offenders.append("{0}:{1}: {2}".format(path, number, stripped))
    assert not offenders, "possible write calls in the extractor:\n" + "\n".join(offenders)
