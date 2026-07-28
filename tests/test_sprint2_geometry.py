"""Focused Sprint 2 tests for direct, targeted geometry context."""

import os
import sys

import pytest


ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "extractor"))

from periscope_extract.geometry import (  # noqa: E402
    GeometryContextError,
    MAX_ENTITY_TOKENS,
    extract_geometry_context,
)


class Base:
    _TYPE = "adsk::core::Base"
    name = None
    entityToken = None
    isValid = True

    @property
    def objectType(self):
        return self._TYPE


class Point(Base):
    _TYPE = "adsk::core::Point3D"

    def __init__(self, x, y, z):
        self.x, self.y, self.z = x, y, z


class Box(Base):
    _TYPE = "adsk::core::BoundingBox3D"

    def __init__(self, minimum, maximum):
        self.minPoint = Point(*minimum)
        self.maxPoint = Point(*maximum)


class Units(Base):
    _TYPE = "adsk::core::UnitsManager"
    defaultLengthUnits = "mm"

    def formatValue(self, value, _unit):
        return "{0:.3f} mm".format(value * 10.0)


class Matrix(Base):
    _TYPE = "adsk::core::Matrix3D"

    def __init__(self, origin=(0, 0, 0)):
        self._origin = Point(*origin)
        self._axes = (
            Point(1, 0, 0),
            Point(0, 1, 0),
            Point(0, 0, 1),
        )

    def asArray(self):
        return [
            1, 0, 0, self._origin.x,
            0, 1, 0, self._origin.y,
            0, 0, 1, self._origin.z,
            0, 0, 0, 1,
        ]

    def getAsCoordinateSystem(self):
        return (self._origin,) + self._axes


class Timeline:
    markerPosition = 27


class Root(Base):
    _TYPE = "adsk::fusion::Component"
    name = "Rack"
    entityToken = "tok:root"
    revisionId = "root-rev"

    def __init__(self, precise=None, fast=None):
        self._precise = precise
        self._fast = fast
        self.precise_reads = 0
        self.fast_reads = 0

    @property
    def preciseBoundingBox(self):
        self.precise_reads += 1
        return self._precise

    @property
    def boundingBox(self):
        self.fast_reads += 1
        return self._fast


class Design(Base):
    _TYPE = "adsk::fusion::Design"

    def __init__(self, root, token_map=None):
        self.rootComponent = root
        self.unitsManager = Units()
        self.timeline = Timeline()
        self.parentDocument = type("Document", (), {"name": "Rack Assembly"})()
        self._token_map = token_map or {}

    def findEntityByToken(self, token):
        return self._token_map.get(token, [])


class Component(Base):
    _TYPE = "adsk::fusion::Component"

    def __init__(self, name, token, box):
        self.name = name
        self.entityToken = token
        self.revisionId = "component-rev"
        self.preciseBoundingBox = box
        self.boundingBox = box


class Occurrence(Base):
    _TYPE = "adsk::fusion::Occurrence"

    def __init__(self, component, box):
        self.name = "Profile:1"
        self.fullPathName = "Frame:1+Profile:1"
        self.entityToken = "tok:occ:current"
        self.component = component
        self.assemblyContext = None
        self.isGrounded = False
        self.isGroundToParent = True
        self.transform2 = Matrix((4.0, 5.0, 6.0))
        self.preciseBoundingBox = box
        self.boundingBox = box

    @property
    def transform(self):
        raise AssertionError("retired Occurrence.transform must not be read")


class Body(Base):
    _TYPE = "adsk::fusion::BRepBody"

    def __init__(self, component, occurrence, box):
        self.name = "Profile body"
        self.entityToken = "tok:body"
        self.parentComponent = component
        self.assemblyContext = occurrence
        self.revisionId = "body-rev"
        self.preciseBoundingBox = box
        self.boundingBox = box


class PlaneGeometry(Base):
    _TYPE = "adsk::core::Plane"
    origin = Point(10, 20, 30)
    normal = Point(0, 0, 1)
    uDirection = Point(1, 0, 0)
    vDirection = Point(0, 1, 0)


class Parameter(Base):
    _TYPE = "adsk::fusion::ModelParameter"
    name = "d8"
    entityToken = "tok:param:d8"
    value = 2.5
    expression = "25 mm"
    unit = "mm"


class OffsetDefinition(Base):
    _TYPE = "adsk::fusion::ConstructionPlaneOffsetDefinition"

    def __init__(self, planar_entity):
        self.planarEntity = planar_entity
        self.offset = Parameter()


class UnsupportedDefinition(Base):
    _TYPE = "adsk::fusion::ConstructionPlaneMidplaneDefinition"


class ConstructionPlane(Base):
    _TYPE = "adsk::fusion::ConstructionPlane"

    def __init__(self, token, component, definition, deletable=True):
        self.name = "Plane8"
        self.entityToken = token
        self.component = component
        self.assemblyContext = None
        self.geometry = PlaneGeometry()
        self.transform = Matrix((10, 20, 30))
        self.definition = definition
        self.isDeletable = deletable
        self.isParametric = True


class UnsupportedEntity(Base):
    _TYPE = "adsk::fusion::BRepFace"
    name = "Face1"
    entityToken = "tok:face"


class InvalidEntity(UnsupportedEntity):
    isValid = False


def _rack_box():
    # Live-aligned root envelope: X overall length, Y height, Z transverse.
    # The separate 507.561 mm corner span is not a root-bound property.
    return Box((0.0, 0.0, 0.0), (104.0, 71.065, 51.106125008637))


def test_precise_root_bounds_report_evaluated_extents_and_units():
    root = Root(precise=_rack_box(), fast=Box((0, 0, 0), (999, 999, 999)))

    payload = extract_geometry_context(Design(root), precision="precise")

    bounds = payload["root_bounds"]
    assert bounds["source"] == "Component.preciseBoundingBox"
    assert bounds["extents"]["x"]["display"] == "1040.000 mm"
    assert bounds["extents"]["y"]["display"] == "710.650 mm"
    assert bounds["extents"]["z"]["value"] == pytest.approx(51.106125008637)
    assert bounds["extents"]["z"]["display"] == "511.061 mm"
    assert bounds["extents"]["classification"] == "derived_from_fusion_geometry"
    assert bounds["extents"]["formula"] == "maximum - minimum per coordinate axis"
    assert bounds["inclusion"] == (
        "evaluated B-Rep bodies only; all other geometry types are ignored"
    )
    assert root.precise_reads == 1
    assert root.fast_reads == 0


def test_fast_bounds_read_only_the_fast_property():
    root = Root(precise=Box((0, 0, 0), (9, 9, 9)), fast=_rack_box())

    payload = extract_geometry_context(Design(root), precision="fast")

    assert payload["root_bounds"]["source"] == "Component.boundingBox"
    assert "not narrowed" in payload["root_bounds"]["inclusion"]
    assert root.fast_reads == 1
    assert root.precise_reads == 0


def test_precise_failure_is_explicit_and_never_falls_back_to_fast():
    root = Root(precise=None, fast=_rack_box())

    payload = extract_geometry_context(Design(root), precision="precise")

    assert payload["root_bounds"]["error"]["code"] == "unavailable"
    assert "no fallback" in payload["root_bounds"]["error"]["message"]
    assert payload["coverage"]["complete"] is False
    assert root.precise_reads == 1
    assert root.fast_reads == 0


def test_request_validation_happens_before_any_fusion_property_read():
    class UntouchableDesign:
        @property
        def rootComponent(self):
            raise AssertionError("validation must happen first")

    with pytest.raises(GeometryContextError) as invalid:
        extract_geometry_context(UntouchableDesign(), precision="approximately")
    assert invalid.value.code == "bad_request"

    with pytest.raises(GeometryContextError) as not_exact:
        extract_geometry_context(UntouchableDesign(), precision="PRECISE")
    assert not_exact.value.code == "bad_request"

    with pytest.raises(GeometryContextError) as too_many:
        extract_geometry_context(
            UntouchableDesign(), entity_tokens=["tok:{0}".format(i) for i in range(MAX_ENTITY_TOKENS + 1)]
        )
    assert too_many.value.code == "bad_request"


def test_occurrence_uses_transform2_and_direct_coordinate_system():
    box = Box((1, 2, 3), (4, 6, 8))
    component = Component("Profile", "tok:component", box)
    occurrence = Occurrence(component, box)
    root = Root(precise=_rack_box(), fast=_rack_box())
    # The saved token can legitimately differ from the current entityToken.
    design = Design(root, {"saved-occ-token": [occurrence]})

    payload = extract_geometry_context(
        design, entity_tokens=["saved-occ-token"], precision="precise"
    )

    context = payload["entities"][0]
    assert context["input_token"] == "saved-occ-token"
    assert context["entity"]["token"] == "tok:occ:current"
    assert context["transform"]["source"] == "Occurrence.transform2"
    assert context["transform"]["origin"]["value"] == {"x": 4.0, "y": 5.0, "z": 6.0}
    assert context["transform"]["x_axis"] == {"x": 1.0, "y": 0.0, "z": 0.0}
    assert context["is_grounded"] is False
    assert context["is_ground_to_parent"] is True
    assert context["bounds"]["coordinate_system"] == "assembly_context"


def test_component_and_body_context_include_owner_revision_and_bounds():
    box = Box((0, 0, 0), (1, 2, 3))
    component = Component("Profile", "tok:component", box)
    occurrence = Occurrence(component, box)
    body = Body(component, occurrence, box)
    design = Design(
        Root(precise=_rack_box(), fast=_rack_box()),
        {"tok:component": [component], "tok:body": [body]},
    )

    payload = extract_geometry_context(
        design, entity_tokens=["tok:component", "tok:body"]
    )

    component_context, body_context = payload["entities"]
    assert component_context["revision_id"] == "component-rev"
    assert component_context["bounds"]["source"] == "Component.preciseBoundingBox"
    assert body_context["owning_component"]["name"] == "Profile"
    assert body_context["assembly_context"]["path"] == "Frame:1+Profile:1"
    assert body_context["revision_id"] == "body-rev"
    assert body_context["bounds"]["source"] == "BRepBody.preciseBoundingBox"


def test_supported_entity_with_missing_required_context_marks_coverage_incomplete():
    component = Component("Empty", "tok:empty", None)
    payload = extract_geometry_context(
        Design(Root(precise=_rack_box()), {"tok:empty": [component]}),
        entity_tokens=["tok:empty"],
    )

    assert payload["coverage"]["resolved_entities"] == 1
    assert payload["coverage"]["incomplete_entities"] == 1
    assert payload["coverage"]["complete"] is False
    assert payload["entities"][0]["bounds"]["error"]["code"] == "unavailable"


def test_partial_occurrence_transform_marks_coverage_incomplete():
    class PartialMatrix(Matrix):
        def getAsCoordinateSystem(self):
            return None

    box = Box((0, 0, 0), (1, 2, 3))
    component = Component("Profile", "tok:component", box)
    occurrence = Occurrence(component, box)
    occurrence.transform2 = PartialMatrix()

    payload = extract_geometry_context(
        Design(Root(precise=_rack_box()), {"tok:occ": [occurrence]}),
        entity_tokens=["tok:occ"],
    )

    assert payload["entities"][0]["transform"]["matrix"] is not None
    assert payload["entities"][0]["transform"].get("origin") is None
    assert payload["coverage"]["incomplete_entities"] == 1
    assert payload["coverage"]["complete"] is False


def test_offset_plane_reports_geometry_reference_and_controlling_parameter():
    box = Box((0, 0, 0), (1, 1, 1))
    component = Component("Frame", "tok:component", box)
    reference = ConstructionPlane("tok:base", component, None, deletable=False)
    plane = ConstructionPlane(
        "tok:plane8", component, OffsetDefinition(reference), deletable=True
    )
    design = Design(
        Root(precise=_rack_box(), fast=_rack_box()), {"tok:plane8": [plane]}
    )

    context = extract_geometry_context(
        design, entity_tokens=["tok:plane8"]
    )["entities"][0]

    assert context["definition_type"] == "ConstructionPlaneOffsetDefinition"
    assert context["definition_supported"] is True
    assert context["definition"]["planar_entity"]["token"] == "tok:base"
    assert context["definition"]["offset"]["value"] == 2.5
    assert context["definition"]["offset"]["expression"] == "25 mm"
    assert context["definition"]["offset"]["token"] == "tok:param:d8"
    assert context["geometry"]["origin"]["value"] == {"x": 10.0, "y": 20.0, "z": 30.0}
    assert context["geometry"]["normal"] == {"x": 0.0, "y": 0.0, "z": 1.0}
    assert context["geometry"]["coordinate_system"] == "native_component_context"


def test_incomplete_supported_plane_definition_marks_coverage_incomplete():
    box = Box((0, 0, 0), (1, 1, 1))
    component = Component("Frame", "tok:component", box)
    plane = ConstructionPlane(
        "tok:plane", component, OffsetDefinition(None), deletable=True
    )
    plane.definition.offset = None

    payload = extract_geometry_context(
        Design(Root(precise=_rack_box()), {"tok:plane": [plane]}),
        entity_tokens=["tok:plane"],
    )

    assert payload["entities"][0]["definition_supported"] is True
    assert payload["coverage"]["incomplete_entities"] == 1
    assert payload["coverage"]["complete"] is False


def test_origin_plane_and_unsupported_definition_are_honest():
    box = Box((0, 0, 0), (1, 1, 1))
    component = Component("Frame", "tok:component", box)
    origin = ConstructionPlane("tok:origin", component, None, deletable=False)
    component.xYConstructionPlane = origin
    midplane = ConstructionPlane(
        "tok:mid", component, UnsupportedDefinition(), deletable=True
    )
    design = Design(
        Root(precise=_rack_box(), fast=_rack_box()),
        {"tok:origin": [origin], "tok:mid": [midplane]},
    )

    origin_context, unsupported_context = extract_geometry_context(
        design, entity_tokens=["tok:origin", "tok:mid"]
    )["entities"]

    assert origin_context["definition_type"] == "OriginConstructionPlane"
    assert origin_context["definition_supported"] is True
    assert origin_context["definition"]["kind"] == "xYConstructionPlane"
    assert unsupported_context["definition_type"] == "ConstructionPlaneMidplaneDefinition"
    assert unsupported_context["definition_supported"] is False


def test_token_failures_are_inline_and_do_not_discard_other_context():
    box = Box((0, 0, 0), (1, 1, 1))
    component = Component("Profile", "tok:component", box)
    design = Design(
        Root(precise=_rack_box(), fast=_rack_box()),
        {
            "ambiguous": [component, Component("Copy", "tok:copy", box)],
            "wrong-type": [UnsupportedEntity()],
            "stale": [InvalidEntity()],
        },
    )

    payload = extract_geometry_context(
        design,
        entity_tokens=["missing", "ambiguous", "wrong-type", "stale", "tok:component"],
    )

    # Add a valid mapping after construction would be too late, so this fourth
    # token intentionally demonstrates a second not-found alongside the others.
    codes = [entry.get("error", {}).get("code") for entry in payload["entities"]]
    assert codes == [
        "not_found",
        "ambiguous_token",
        "unsupported",
        "not_found",
        "not_found",
    ]
    assert payload["coverage"]["failed_entities"] == 5
    assert payload["coverage"]["complete"] is False
