"""Focused contract tests for Sprint 2 token-addressed measurement."""

import math
import os
import sys

import pytest


ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "extractor"))

from periscope_extract.measurement import MeasurementError, measure  # noqa: E402


class Point:
    def __init__(self, x, y, z):
        self.x = x
        self.y = y
        self.z = z


class Geometry:
    def __init__(self, kind, center=None):
        self.objectType = "adsk::core::{0}".format(kind)
        self.center = center


class Entity:
    def __init__(self, kind, token, name=None, geometry=None, valid=True):
        self.objectType = "adsk::fusion::{0}".format(kind)
        self.entityToken = token
        self.name = name or kind
        self.geometry = geometry
        self.isValid = valid
        self.assemblyContext = None


class Units:
    internalUnits = "cm"
    defaultLengthUnits = "mm"

    def formatValue(self, value, unit):
        if unit == "deg":
            return "{0:.3f} deg".format(math.degrees(value))
        return "{0:.3f} mm".format(value * 10.0)


class Timeline:
    markerPosition = 37


class Document:
    name = "Measurement Fixture"


class Design:
    def __init__(self, mapping):
        self._mapping = mapping
        self.unitsManager = Units()
        self.timeline = Timeline()
        self.parentDocument = Document()

    def findEntityByToken(self, token):
        return self._mapping.get(token, [])


class MeasureResults:
    def __init__(self, value, one=None, two=None, three=None):
        self.value = value
        self.positionOne = one
        self.positionTwo = two
        self.positionThree = three


class MeasureManager:
    def __init__(self, minimum=None, angle=None):
        self.minimum = minimum
        self.angle = angle
        self.calls = []

    def measureMinimumDistance(self, *entities):
        self.calls.append(("minimum", entities))
        return self.minimum

    def measureAngle(self, *entities):
        self.calls.append(("angle", entities))
        return self.angle


class App:
    def __init__(self, manager):
        self.measureManager = manager


def _entity(kind, token, geometry=None):
    return Entity(kind, token, geometry=geometry)


def test_minimum_distance_is_direct_and_preserves_closest_points_and_units():
    one = _entity("Occurrence", "tok:one")
    two = _entity("BRepBody", "tok:two")
    result = MeasureResults(44.16, Point(1, 2, 3), Point(45.16, 2, 3))
    manager = MeasureManager(minimum=result)

    payload = measure(
        App(manager), Design({"tok:one": [one], "tok:two": [two]}),
        "minimum_distance", "tok:one", "tok:two",
    )

    assert manager.calls == [("minimum", (one, two))]
    assert payload["method"] == "MeasureManager.measureMinimumDistance"
    assert payload["classification"] == "fusion_measured"
    assert payload["value"] == pytest.approx(44.16)
    assert payload["internal_unit"] == "cm"
    assert payload["display"] == "441.600 mm"
    assert payload["display_unit"] == "mm"
    assert payload["position_one"]["coordinates_cm"] == [1.0, 2.0, 3.0]
    assert payload["position_two"]["formatted_coordinates"][0] == "451.600 mm"
    assert payload["inputs"][0]["input_token"] == "tok:one"
    assert payload["inputs"][1]["type"] == "BRepBody"
    assert payload["document"] == "Measurement Fixture"
    assert payload["default_length_units"] == "mm"
    assert payload["timeline_marker_position"] == 37.0
    assert payload["warnings"] == []


def test_measurement_reports_resolved_document_separately_from_request():
    one = _entity("BRepBody", "tok:one")
    two = _entity("BRepBody", "tok:two")
    payload = measure(
        App(MeasureManager(minimum=MeasureResults(1.0))),
        Design({"tok:one": [one], "tok:two": [two]}),
        "minimum_distance", "tok:one", "tok:two",
        document_name="Measure",
    )

    assert payload["document"] == "Measurement Fixture"
    assert payload["requested_document"] == "Measure"


def test_missing_token_is_not_found_and_names_position_and_document():
    design = Design({})

    with pytest.raises(MeasurementError) as caught:
        measure(App(MeasureManager()), design, "minimum_distance", "missing", "also-missing")

    assert caught.value.code == "not_found"
    assert "entity_token_one" in caught.value.message
    assert "Measurement Fixture" in caught.value.message
    assert caught.value.detail["input_token"] == "missing"


def test_multiple_matches_are_ambiguous_and_candidates_are_concise():
    design = Design({
        "duplicate": [
            _entity("BRepFace", "tok:a"),
            _entity("BRepFace", "tok:b"),
        ]
    })

    with pytest.raises(MeasurementError) as caught:
        measure(App(MeasureManager()), design, "minimum_distance", "duplicate", "unused")

    assert caught.value.code == "ambiguous_token"
    assert caught.value.detail["candidate_count"] == 2
    assert caught.value.detail["candidates"] == [
        {"type": "BRepFace", "name": "BRepFace"},
        {"type": "BRepFace", "name": "BRepFace"},
    ]


@pytest.mark.parametrize("token", [None, "", "   ", 123])
def test_invalid_token_value_is_bad_request(token):
    with pytest.raises(MeasurementError) as caught:
        measure(App(MeasureManager()), Design({}), "minimum_distance", token, "tok:two")

    assert caught.value.code == "bad_request"
    assert "entity_token_one" in caught.value.message


def test_invalid_resolved_entity_is_not_found():
    invalid = _entity("BRepFace", "tok:invalid")
    invalid.isValid = False

    with pytest.raises(MeasurementError) as caught:
        measure(
            App(MeasureManager()),
            Design({"tok:invalid": [invalid]}),
            "minimum_distance", "tok:invalid", "tok:two",
        )

    assert caught.value.code == "not_found"
    assert "invalid Fusion entity" in caught.value.message


def test_minimum_distance_rejects_undocumented_entity_type_before_manager_call():
    component = _entity("Component", "tok:component")
    body = _entity("BRepBody", "tok:body")
    manager = MeasureManager(minimum=MeasureResults(1))

    with pytest.raises(MeasurementError) as caught:
        measure(
            App(manager),
            Design({"tok:component": [component], "tok:body": [body]}),
            "minimum_distance", "tok:component", "tok:body",
        )

    assert caught.value.code == "unsupported"
    assert "Component" in caught.value.message
    assert manager.calls == []


def test_two_entity_angle_requires_directly_supported_geometry_and_reports_degrees():
    plane = _entity("BRepFace", "tok:plane", Geometry("Plane"))
    line = _entity("BRepEdge", "tok:line", Geometry("Line3D"))
    result = MeasureResults(
        math.pi / 2, Point(0, 0, 0), Point(1, 0, 0), Point(0, 1, 0)
    )
    manager = MeasureManager(angle=result)

    payload = measure(
        App(manager), Design({"tok:plane": [plane], "tok:line": [line]}),
        "angle", "tok:plane", "tok:line",
    )

    assert manager.calls == [("angle", (plane, line))]
    assert payload["internal_unit"] == "rad"
    assert payload["value"] == pytest.approx(math.pi / 2)
    assert payload["degrees"] == pytest.approx(90.0)
    assert payload["display"] == "90.000 deg"
    assert payload["degrees_display"] == "90.000 deg"
    assert payload["display_unit"] == "deg"
    assert payload["position_three"]["coordinates_cm"] == [0.0, 1.0, 0.0]


def test_three_point_angle_calls_measure_manager_with_apex_as_second_input():
    one = _entity("BRepVertex", "tok:one")
    apex = _entity("ConstructionPoint", "tok:apex")
    three = _entity("SketchPoint", "tok:three")
    result = MeasureResults(0.25, Point(0, 0, 0), Point(1, 0, 0), Point(1, 1, 0))
    manager = MeasureManager(angle=result)

    payload = measure(
        App(manager),
        Design({"tok:one": [one], "tok:apex": [apex], "tok:three": [three]}),
        "angle", "tok:one", "tok:apex", "tok:three",
    )

    assert manager.calls == [("angle", (one, apex, three))]
    assert payload["position_three"]["coordinates_cm"] == [1.0, 1.0, 0.0]
    assert [item["input_token"] for item in payload["inputs"]] == [
        "tok:one", "tok:apex", "tok:three"
    ]


def test_three_point_angle_refuses_non_point_input():
    one = _entity("BRepVertex", "tok:one")
    line = _entity("SketchLine", "tok:line")
    three = _entity("SketchPoint", "tok:three")

    with pytest.raises(MeasurementError) as caught:
        measure(
            App(MeasureManager()),
            Design({"tok:one": [one], "tok:line": [line], "tok:three": [three]}),
            "angle", "tok:one", "tok:line", "tok:three",
        )

    assert caught.value.code == "unsupported"
    assert "Three-point angles" in caught.value.message


def test_curved_edge_is_not_silently_accepted_as_linear_angle_geometry():
    arc = _entity("BRepEdge", "tok:arc", Geometry("Arc3D", Point(0, 0, 0)))
    axis = _entity("ConstructionAxis", "tok:axis")

    with pytest.raises(MeasurementError) as caught:
        measure(
            App(MeasureManager()),
            Design({"tok:arc": [arc], "tok:axis": [axis]}),
            "angle", "tok:arc", "tok:axis",
        )

    assert caught.value.code == "unsupported"
    assert "Arc3D geometry" in caught.value.message


def test_center_distance_uses_only_fusion_provided_circular_edge_centres():
    one = _entity("BRepEdge", "tok:one", Geometry("Circle3D", Point(0, 0, 0)))
    two = _entity("BRepEdge", "tok:two", Geometry("Arc3D", Point(46.51, 0, 0)))
    one.assemblyContext = _entity("Occurrence", "tok:occ:one")
    two.assemblyContext = _entity("Occurrence", "tok:occ:two")

    payload = measure(
        App(MeasureManager()), Design({"tok:one": [one], "tok:two": [two]}),
        "center_distance", "tok:one", "tok:two",
    )

    assert payload["method"] == "geometry_centres"
    assert payload["classification"] == "derived_from_fusion_geometry"
    assert payload["value"] == pytest.approx(46.51)
    assert payload["display"] == "465.100 mm"
    assert payload["display_unit"] == "mm"
    assert payload["position_two"]["coordinates_cm"] == [46.51, 0.0, 0.0]
    assert payload["position_one"]["coordinate_context"]["kind"] == "assembly_context"
    assert payload["calculation"]["formula"].startswith("sqrt(")
    assert "Fusion-provided" in payload["calculation"]["inputs"]
    assert "compatible coordinate context" in payload["calculation"]["assumptions"]


def test_center_distance_refuses_mixed_coordinate_contexts():
    proxy = _entity("BRepEdge", "tok:proxy", Geometry("Circle3D", Point(0, 0, 0)))
    native = _entity("BRepEdge", "tok:native", Geometry("Circle3D", Point(1, 0, 0)))
    proxy.assemblyContext = _entity("Occurrence", "tok:occ")
    component = _entity("Component", "tok:component")
    native.body = type("Body", (), {"parentComponent": component})()

    with pytest.raises(MeasurementError) as caught:
        measure(
            App(MeasureManager()),
            Design({"tok:proxy": [proxy], "tok:native": [native]}),
            "center_distance", "tok:proxy", "tok:native",
        )

    assert caught.value.code == "unsupported"
    assert "will not mix" in caught.value.message


@pytest.mark.parametrize(
    "entity",
    [
        _entity("BRepEdge", "tok:line", Geometry("Line3D")),
        _entity("ConstructionAxis", "tok:axis"),
    ],
)
def test_center_distance_refuses_geometry_without_a_unique_circular_centre(entity):
    circular = _entity("BRepEdge", "tok:circle", Geometry("Circle3D", Point(0, 0, 0)))
    design = Design({entity.entityToken: [entity], "tok:circle": [circular]})

    with pytest.raises(MeasurementError) as caught:
        measure(
            App(MeasureManager()), design, "center_distance",
            entity.entityToken, "tok:circle",
        )

    assert caught.value.code == "unsupported"
    assert "circular or arc BRepEdge" in caught.value.message


def test_no_measure_results_is_an_explicit_unsupported_capability_result():
    one = _entity("BRepBody", "tok:one")
    two = _entity("BRepBody", "tok:two")

    with pytest.raises(MeasurementError) as caught:
        measure(
            App(MeasureManager(minimum=None)),
            Design({"tok:one": [one], "tok:two": [two]}),
            "minimum_distance", "tok:one", "tok:two",
        )

    assert caught.value.code == "unsupported"
    assert "no MeasureResults" in caught.value.message


def test_third_token_is_rejected_for_non_angle_kind():
    with pytest.raises(MeasurementError) as caught:
        measure(
            App(MeasureManager()), Design({}), "center_distance",
            "tok:one", "tok:two", "tok:three",
        )

    assert caught.value.code == "bad_request"
    assert "only valid" in caught.value.message


def test_unknown_kind_is_bad_request_before_token_resolution():
    with pytest.raises(MeasurementError) as caught:
        measure(App(MeasureManager()), Design({}), "projected", "one", "two")

    assert caught.value.code == "bad_request"
    assert "minimum_distance" in caught.value.message
