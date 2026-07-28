"""Sprint 2 transport contracts: extractor -> bridge -> real stdio MCP."""

import json
import math
import os
import sys
from types import SimpleNamespace
from urllib.parse import urlencode

import pytest


ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "extractor"))
sys.path.insert(0, os.path.join(ROOT, "addin", "Periscope"))
sys.path.insert(0, os.path.join(ROOT, "server"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fakefusion  # noqa: E402
from periscope_bridge import errors  # noqa: E402
from test_bridge import Harness, fetch  # noqa: E402


class _Point:
    def __init__(self, x, y, z):
        self.x, self.y, self.z = x, y, z


class _Box:
    def __init__(self, minimum, maximum):
        self.minPoint = _Point(*minimum)
        self.maxPoint = _Point(*maximum)


class _MeasureManager:
    def __init__(self):
        self.calls = []

    def measureMinimumDistance(self, one, two):
        self.calls.append(("minimum_distance", one, two))
        return SimpleNamespace(
            value=44.16,
            positionOne=_Point(0, 0, 0),
            positionTwo=_Point(44.16, 0, 0),
        )

    def measureAngle(self, one, two, three=None):
        self.calls.append(("angle", one, two, three))
        return SimpleNamespace(
            value=math.pi / 2,
            positionOne=_Point(0, 0, 0),
            positionTwo=_Point(1, 0, 0),
            positionThree=_Point(0, 1, 0),
        )


def _prepare_sprint2(harness):
    one = fakefusion.Face("MeasureOne", "Plane")
    two = fakefusion.Face("MeasureTwo", "Plane")
    mapping = {"tok:one": [one], "tok:two": [two], "ambiguous": [one, two]}
    harness.design.findEntityByToken = lambda token: mapping.get(token, [])
    harness.app.measureManager = _MeasureManager()
    harness.design.rootComponent.preciseBoundingBox = _Box(
        (0.0, -2.0, 0.0), (50.7561, 2.0, 71.065)
    )
    harness.design.rootComponent.boundingBox = _Box(
        (-0.1, -2.1, -0.1), (50.8561, 2.1, 71.165)
    )


@pytest.fixture
def sprint2_bridge():
    harness = Harness(timeout_s=3.0)
    _prepare_sprint2(harness)
    yield harness
    harness.close()


def test_new_http_routes_return_direct_measurement_and_precise_bounds(sprint2_bridge):
    query = urlencode({
        "kind": "minimum_distance",
        "entity_token_one": "tok:one",
        "entity_token_two": "tok:two",
    })
    status, measured = fetch(sprint2_bridge, "/measure?" + query)
    assert status == 200
    assert measured["data"]["classification"] == "fusion_measured"
    assert measured["data"]["value"] == pytest.approx(44.16)
    assert measured["data"]["display"] == "441.60 mm"

    status, geometry = fetch(sprint2_bridge, "/geometry_context?precision=precise")
    assert status == 200
    bounds = geometry["data"]["root_bounds"]
    assert bounds["source"] == "Component.preciseBoundingBox"
    assert bounds["extents"]["x"]["display"] == "507.56 mm"
    assert bounds["extents"]["z"]["display"] == "710.65 mm"


def test_ambiguous_measurement_token_reaches_http_as_409(sprint2_bridge):
    query = urlencode({
        "kind": "minimum_distance",
        "entity_token_one": "ambiguous",
        "entity_token_two": "tok:two",
    })
    status, payload = fetch(sprint2_bridge, "/measure?" + query)
    assert status == 409
    assert payload["error"]["code"] == errors.AMBIGUOUS_TOKEN
    assert payload["error"]["detail"]["candidate_count"] == 2


def test_geometry_token_list_is_json_on_the_get_wire(sprint2_bridge):
    query = urlencode({
        "precision": "precise",
        "entity_tokens": json.dumps(["missing", "tok:one"]),
    })
    status, payload = fetch(sprint2_bridge, "/geometry_context?" + query)
    assert status == 200
    assert [entry["error"]["code"] for entry in payload["data"]["entities"]] == [
        "not_found",
        "unsupported",
    ]


def test_geometry_rejects_more_than_32_tokens_at_the_bridge_boundary(sprint2_bridge):
    query = urlencode({
        "entity_tokens": json.dumps(["tok:{0}".format(i) for i in range(33)]),
    })
    status, payload = fetch(sprint2_bridge, "/geometry_context?" + query)
    assert status == 400
    assert payload["error"]["code"] == errors.BAD_REQUEST
    assert payload["error"]["detail"] == {"received": 33, "maximum": 32}


def test_both_new_tools_round_trip_through_real_stdio_mcp(sprint2_bridge, tmp_path):
    pytest.importorskip("mcp.client.stdio")
    from test_mcp_server import _payload, run

    async def body(session):
        return {
            "measure": _payload(await session.call_tool("measure", {
                "kind": "minimum_distance",
                "entity_token_one": "tok:one",
                "entity_token_two": "tok:two",
            })),
            "geometry": _payload(await session.call_tool("get_geometry_context", {
                "precision": "precise",
            })),
        }

    data = run(sprint2_bridge.port, tmp_path, body)
    assert data["measure"]["value"] == pytest.approx(44.16)
    assert data["geometry"]["root_bounds"]["extents"]["z"]["value"] == pytest.approx(71.065)


def test_all_shipped_versions_are_1_1_0():
    import periscope_extract
    import periscope_mcp
    from periscope_bridge import __version__ as bridge_version
    from periscope_bridge import addin

    with open(os.path.join(ROOT, "addin", "Periscope", "Periscope.manifest"),
              "r", encoding="utf-8") as fh:
        manifest = json.load(fh)

    assert {
        periscope_extract.__version__,
        periscope_mcp.__version__,
        bridge_version,
        addin.__version__,
        manifest["version"],
    } == {"1.1.0"}
