"""End-to-end: a real MCP client drives the real server over stdio.

The only fake in this chain is Fusion itself. The MCP server runs as a genuine
subprocess speaking stdio JSON-RPC, talking HTTP to the genuine add-in bridge
code, which marshals onto a simulated main thread.

That makes this the test that would catch the failures which are invisible
everywhere else: a tool that does not register, a schema the client rejects, a
stray write to stdout corrupting the protocol, or an error that reaches the
model as a successful-looking answer.
"""

import asyncio
import json
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_bridge import Harness, TOKEN  # noqa: E402

mcp_client = pytest.importorskip("mcp.client.stdio")
from mcp import ClientSession, StdioServerParameters  # noqa: E402
from mcp.client.stdio import stdio_client  # noqa: E402

TOOL_NAMES = {
    "fusion_health",
    "get_session_info",
    "get_assembly_tree",
    "get_joints",
    "get_rigid_groups",
    "get_constraints",
    "get_timeline",
    "get_parameters",
    "measure",
    "get_geometry_context",
    "get_selection",
    "capture_viewport",
}


def server_params(port, home):
    env = dict(os.environ)
    env["PYTHONPATH"] = os.path.join(ROOT, "server")
    env["PERISCOPE_HOME"] = str(home)
    env["PERISCOPE_PORT"] = str(port)
    env["PERISCOPE_TOKEN"] = TOKEN
    return StdioServerParameters(
        command=sys.executable, args=["-m", "periscope_mcp"], env=env
    )


async def _with_session(port, home, body):
    async with stdio_client(server_params(port, home)) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            return await body(session)


def run(port, home, body):
    return asyncio.run(_with_session(port, home, body))


@pytest.fixture(scope="module")
def live(tmp_path_factory):
    harness = Harness(timeout_s=3.0)
    home = tmp_path_factory.mktemp("periscope-home")
    (home / "token").write_text(TOKEN, encoding="utf-8")
    (home / "config.json").write_text(json.dumps({
        "config_version": 1,
        "host": "127.0.0.1",
        "port": harness.port,
        "token_file": str(home / "token"),
        "request_timeout_s": 3.0,
        "log_dir": str(home / "logs"),
    }), encoding="utf-8")
    yield harness, home
    harness.close()


# -- registration -----------------------------------------------------------


def test_all_twelve_tools_are_registered(live):
    harness, home = live

    async def body(session):
        return await session.list_tools()

    result = run(harness.port, home, body)
    names = {tool.name for tool in result.tools}
    assert names == TOOL_NAMES, "tool surface drifted: {0}".format(names ^ TOOL_NAMES)


def test_model_instructions_require_direct_measurement_and_honest_derivation():
    from periscope_mcp.server import INSTRUCTIONS

    normalized = " ".join(INSTRUCTIONS.lower().split())
    assert "prefer `measure`" in normalized
    assert "precise evaluated bounds" in normalized
    assert "label arithmetic as derived" in normalized
    assert "never claim exact parallelism" in normalized
    assert "viewport appearance" in normalized
    assert "zero offset" in normalized


def test_every_tool_is_annotated_read_only(live):
    harness, home = live

    async def body(session):
        return await session.list_tools()

    result = run(harness.port, home, body)
    for tool in result.tools:
        assert tool.annotations is not None, tool.name
        assert tool.annotations.readOnlyHint is True, tool.name
        assert tool.annotations.destructiveHint is False, tool.name


def test_every_tool_has_a_description_worth_reading(live):
    harness, home = live

    async def body(session):
        return await session.list_tools()

    result = run(harness.port, home, body)
    for tool in result.tools:
        # The description is the only thing the model reads before choosing a
        # tool, so a stub description is a real defect.
        assert tool.description and len(tool.description) > 120, tool.name


# -- calls ------------------------------------------------------------------


def _payload(result):
    assert not result.isError, result.content
    if result.structuredContent:
        return result.structuredContent
    return json.loads(result.content[0].text)


def test_health_round_trips(live):
    harness, home = live

    async def body(session):
        return await session.call_tool("fusion_health", {})

    data = _payload(run(harness.port, home, body))
    assert data["reachable"] is True
    assert data["fusion_responsive"] is True
    assert data["active_document"] == "PeriscopeTest v3"


def test_the_canonical_question_is_answerable(live):
    """The spec's acceptance scenario, reduced to the data the model would use:
    list joints, rigid groups and constraints, and say which are in error."""
    harness, home = live

    async def body(session):
        return {
            "joints": _payload(await session.call_tool("get_joints", {})),
            "groups": _payload(await session.call_tool("get_rigid_groups", {})),
            "constraints": _payload(await session.call_tool("get_constraints", {})),
            "timeline": _payload(await session.call_tool("get_timeline", {})),
        }

    data = run(harness.port, home, body)

    assert any(j.get("name") == "Rev1" for j in data["joints"]["joints"])
    assert {g["name"] for g in data["groups"]["rigid_groups"]} == {"RigidGroup1", "RigidGroup2"}

    unhealthy = data["constraints"]["unhealthy"]
    assert [u["name"] for u in unhealthy] == ["Align1"]
    assert "conflicts with previous selections" in unhealthy[0]["message"]
    assert set(unhealthy[0]["involves_occurrences"]) == {"Bracket:1", "Plate:1"}

    # And the timeline corroborates it, which is how the model cross-checks.
    assert {i["name"] for i in data["timeline"]["unhealthy"]} == {"RigidGroup2", "Align1"}


def test_coverage_block_survives_the_round_trip(live):
    harness, home = live

    async def body(session):
        return await session.call_tool("get_constraints", {})

    data = _payload(run(harness.port, home, body))
    assert data["coverage"]["supported"] is True
    assert any("Align / Angle / Center / Tangent" in c for c in data["coverage"]["cannot_read"])


def test_viewport_returns_image_content(live):
    harness, home = live

    async def body(session):
        return await session.call_tool("capture_viewport", {})

    result = run(harness.port, home, body)
    assert not result.isError, result.content
    image = result.content[0]
    assert image.type == "image"
    assert image.mimeType == "image/png"
    assert image.data


def test_document_selector_is_plumbed_through(live):
    harness, home = live

    async def body(session):
        return await session.call_tool("get_session_info", {"document": "PeriscopeTest v3"})

    data = _payload(run(harness.port, home, body))
    assert data["active_document"] == "PeriscopeTest v3"


# -- errors -----------------------------------------------------------------


def test_unknown_document_reaches_the_model_as_an_error_not_an_answer(live):
    harness, home = live

    async def body(session):
        return await session.call_tool("get_joints", {"document": "Nonexistent"})

    result = run(harness.port, home, body)
    # Raising rather than returning is what sets isError; a returned string
    # would read to the model as the answer to the question.
    assert result.isError
    text = result.content[0].text
    assert "[not_found]" in text
    assert "PeriscopeTest v3" in text


def test_a_dead_bridge_produces_an_actionable_error(tmp_path):
    """Fusion closed, or the add-in never started: the most common failure."""
    home = tmp_path / "home"
    home.mkdir()
    (home / "token").write_text(TOKEN, encoding="utf-8")
    dead_port = 18999

    async def body(session):
        return await session.call_tool("get_joints", {})

    result = run(dead_port, home, body)
    assert result.isError
    text = result.content[0].text
    assert "[bridge_unreachable]" in text
    assert "Shift+S" in text


def test_health_explains_a_dead_bridge_instead_of_failing(tmp_path):
    """fusion_health is a diagnostic: it must answer when everything else cannot."""
    home = tmp_path / "home"
    home.mkdir()
    (home / "token").write_text(TOKEN, encoding="utf-8")

    async def body(session):
        return await session.call_tool("fusion_health", {})

    result = run(18999, home, body)
    assert not result.isError
    data = _payload(result)
    assert data["reachable"] is False
    assert data["error"]["code"] == "bridge_unreachable"
    assert "Shift+S" in data["error"]["fix"]


def test_fusion_busy_reaches_the_model_with_the_right_code(live):
    harness, home = live
    # Starting a fresh MCP stdio subprocess can itself take several seconds on
    # Windows. Keep the fake Fusion block comfortably beyond that startup so
    # this tests busy propagation instead of racing the clock.
    harness.app.block(30.0)
    try:
        async def body(session):
            return await session.call_tool("get_timeline", {})

        result = run(harness.port, home, body)
        assert result.isError
        text = result.content[0].text
        assert "[fusion_busy]" in text
        assert "dialog" in text
    finally:
        harness.app.block(0.0)
