"""Focused Sprint 2 coverage for improved existing extractor tools."""

import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "extractor"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fakefusion  # noqa: E402
import periscope_extract as extract  # noqa: E402
from periscope_extract import params as params_module  # noqa: E402
from periscope_extract import tree  # noqa: E402


class _SketchEntity(fakefusion.Base):
    def __init__(self, kind, token, context=None):
        self._TYPE = "adsk::fusion::" + kind
        self.entityToken = token
        self.assemblyContext = context


class _CountingCollection(fakefusion.Collection):
    def __init__(self, items=None):
        super().__init__(items)
        self.count_reads = 0

    @property
    def count(self):
        self.count_reads += 1
        return len(self._items)


class _Sketch(fakefusion.Base):
    _TYPE = "adsk::fusion::Sketch"

    def __init__(self, component):
        self.name = "Profile sketch"
        self.entityToken = "tok:sketch:profile"
        self.parentComponent = component
        self.assemblyContext = None
        self.sketchDimensions = _CountingCollection()


class _Dimension(fakefusion.Base):
    def __init__(self, kind, parameter, sketch, token, context=None, **fields):
        self._TYPE = "adsk::fusion::" + kind
        self.parameter = parameter
        self.parentSketch = sketch
        self.entityToken = token
        self.isDriving = True
        self.assemblyContext = context
        for name, value in fields.items():
            setattr(self, name, value)


class _ParameterDesign:
    def __init__(self, parameters):
        self.unitsManager = fakefusion.UnitsManager()
        self.userParameters = fakefusion.Collection()
        self.allParameters = fakefusion.Collection(parameters)


def _dimension_scenario():
    component = fakefusion.Component("Profile")
    occurrence = fakefusion.Occurrence("Profile:1", component)
    sketch = _Sketch(component)

    entities = {
        "point_one": _SketchEntity("SketchPoint", "tok:point:1", occurrence),
        "point_two": _SketchEntity("SketchPoint", "tok:point:2", occurrence),
        "line_one": _SketchEntity("SketchLine", "tok:line:1", occurrence),
        "line_two": _SketchEntity("SketchLine", "tok:line:2", occurrence),
        "circle": _SketchEntity("SketchCircle", "tok:circle", occurrence),
        "arc": _SketchEntity("SketchArc", "tok:arc", occurrence),
    }

    parameters = []
    dimensions = []

    def add(name, kind, **fields):
        parameter = fakefusion.Parameter(name, 1.0, expression="10 mm")
        parameter.component = component
        dimension = _Dimension(
            kind,
            parameter,
            sketch,
            "tok:dimension:" + name,
            context=occurrence,
            **fields
        )
        parameter.createdBy = dimension
        parameters.append(parameter)
        dimensions.append(dimension)

    add(
        "d_linear",
        "SketchLinearDimension",
        entityOne=entities["point_one"],
        entityTwo=entities["point_two"],
        orientation=1,
    )
    add(
        "d_angular",
        "SketchAngularDimension",
        lineOne=entities["line_one"],
        lineTwo=entities["line_two"],
    )
    add("d_diameter", "SketchDiameterDimension", entity=entities["circle"])
    add("d_radial", "SketchRadialDimension", entity=entities["arc"])
    add("d_offset", "SketchOffsetDimension")
    sketch.sketchDimensions = _CountingCollection(dimensions)
    return _ParameterDesign(parameters), sketch.sketchDimensions


def test_parameter_dimension_attachments_are_direct_and_bounded():
    design, dimensions = _dimension_scenario()
    payload = extract.extract_parameters(design)
    params = {item["name"]: item for item in payload["model_parameters"]}

    assert "not final evaluated dimensions" in payload["note"]
    assert dimensions.count_reads == 1

    linear = params["d_linear"]
    assert linear["created_by"]["token"] == "tok:dimension:d_linear"
    assert linear["created_by"]["component"]["token"] == "tok:comp:Profile"
    assert linear["created_by"]["assembly_context"]["path"] == "Profile:1"
    assert linear["dimension_attachment"] == {
        "type": "SketchLinearDimension",
        "token": "tok:dimension:d_linear",
        "parent_sketch": {
            "type": "Sketch",
            "name": "Profile sketch",
            "token": "tok:sketch:profile",
        },
        "is_driving": True,
        "attachment_supported": True,
        "orientation": "horizontal",
        "entity_one": {
            "type": "SketchPoint",
            "token": "tok:point:1",
            "occurrence_path": "Profile:1",
        },
        "entity_two": {
            "type": "SketchPoint",
            "token": "tok:point:2",
            "occurrence_path": "Profile:1",
        },
    }

    angular = params["d_angular"]["dimension_attachment"]
    assert angular["line_one"]["token"] == "tok:line:1"
    assert angular["line_two"]["token"] == "tok:line:2"
    assert params["d_diameter"]["dimension_attachment"]["entity"]["token"] == "tok:circle"
    assert params["d_radial"]["dimension_attachment"]["entity"]["token"] == "tok:arc"

    unsupported = params["d_offset"]["dimension_attachment"]
    assert unsupported["type"] == "SketchOffsetDimension"
    assert unsupported["attachment_supported"] is False
    assert "entity" not in unsupported


def test_parameter_dimensions_attach_when_fusion_reports_creator_as_sketch():
    design, dimensions = _dimension_scenario()
    sketch = dimensions.item(0).parentSketch
    for dimension in dimensions:
        dimension.parameter.createdBy = sketch

    payload = extract.extract_parameters(design)
    params = {item["name"]: item for item in payload["model_parameters"]}

    assert dimensions.count_reads == 1
    assert params["d_linear"]["created_by"]["type"] == "Sketch"
    assert params["d_linear"]["created_by"]["token"] == "tok:sketch:profile"
    assert params["d_linear"]["dimension_attachment"]["type"] == "SketchLinearDimension"
    assert params["d_linear"]["dimension_attachment"]["entity_one"]["token"] == "tok:point:1"
    assert params["d_angular"]["dimension_attachment"]["type"] == "SketchAngularDimension"
    assert params["d_diameter"]["dimension_attachment"]["type"] == "SketchDiameterDimension"
    assert params["d_radial"]["dimension_attachment"]["type"] == "SketchRadialDimension"
    assert params["d_offset"]["dimension_attachment"]["attachment_supported"] is False


def test_parameter_attachment_budget_keeps_base_fields_and_reports_skips(monkeypatch):
    design, dimensions = _dimension_scenario()
    sketch = dimensions.item(0).parentSketch
    for dimension in dimensions:
        dimension.parameter.createdBy = sketch

    ticks = iter((0.0, 0.0, 1.0, 4.1))
    monkeypatch.setattr(params_module, "monotonic", lambda: next(ticks))

    payload = extract.extract_parameters(design)
    params = {item["name"]: item for item in payload["model_parameters"]}

    assert dimensions.count_reads == 1
    assert params["d_linear"]["dimension_attachment"]["type"] == "SketchLinearDimension"
    assert params["d_angular"]["dimension_attachment"]["type"] == "SketchAngularDimension"
    assert "dimension_attachment" not in params["d_diameter"]
    assert params["d_diameter"]["created_by"]["type"] == "Sketch"
    assert payload["dimension_attachment_coverage"] == {
        "complete": False,
        "budget_seconds": 4.0,
        "parameters_inspected": 2,
        "parameters_skipped": 3,
        "attachments_reported": 2,
    }
    assert any(
        warning.get("where") == "dimension_attachment_coverage"
        and "Base parameter and provenance fields remain available" in warning.get("message", "")
        for warning in payload["warnings"]
    )


class _GuardedOccurrence(fakefusion.Base):
    _TYPE = "adsk::fusion::Occurrence"

    def __init__(self, optional_reads):
        self._optional_reads = optional_reads
        self.name = "Cheap:1"
        self.fullPathName = "Cheap:1"
        self.entityToken = "tok:occ:cheap"
        self.component = fakefusion.Component("Cheap")
        self.isGrounded = False
        self.isGroundToParent = False
        self.isLightBulbOn = True
        self.isVisible = True
        self.isReferencedComponent = False
        self.isActive = False
        self.isIsolated = False
        self.childOccurrences = fakefusion.Collection()

    def _optional(self, name):
        self._optional_reads.append(name)
        raise AssertionError("identity mode read optional " + name)

    @property
    def joints(self):
        return self._optional("joints")

    @property
    def asBuiltJoints(self):
        return self._optional("asBuiltJoints")

    @property
    def rigidGroups(self):
        return self._optional("rigidGroups")

    @property
    def bRepBodies(self):
        return self._optional("bRepBodies")

    @property
    def healthState(self):
        return self._optional("healthState")

    @property
    def timelineObject(self):
        return self._optional("timelineObject")


class _GuardedRoot:
    def __init__(self, occurrence, optional_reads):
        self.name = "Assembly"
        self.entityToken = "tok:component:assembly"
        self.partNumber = "ASSEMBLY"
        self.description = ""
        self.occurrences = fakefusion.Collection([occurrence])
        self._optional_reads = optional_reads

    @property
    def allOccurrences(self):
        self._optional_reads.append("allOccurrences")
        raise AssertionError("identity mode read optional allOccurrences")


class _ArrayOnlyOccurrences:
    """Proves the tree takes Fusion's one-call snapshot path when available."""

    def __init__(self, items):
        self._items = list(items)
        self.as_array_reads = 0
        self.count_reads = 0
        self.item_reads = 0

    def asArray(self):
        self.as_array_reads += 1
        return list(self._items)

    @property
    def count(self):
        self.count_reads += 1
        raise AssertionError("asArray path must not read count")

    def item(self, _index):
        self.item_reads += 1
        raise AssertionError("asArray path must not call item")


def test_tree_identity_is_default_and_skips_optional_count_and_health_reads():
    optional_reads = []
    occurrence = _GuardedOccurrence(optional_reads)
    design = type("Design", (), {
        "rootComponent": _GuardedRoot(occurrence, optional_reads)
    })()

    payload = extract.extract_tree(design)

    assert payload["detail"] == "identity"
    assert payload["occurrence_count"] == 1
    assert "total_occurrences" not in payload
    assert "contains" not in payload["occurrences"][0]
    assert "health" not in payload["occurrences"][0]
    assert optional_reads == []
    assert "warnings" not in payload


def test_tree_prefers_as_array_without_count_or_item_proxy_reads():
    optional_reads = []
    child = _GuardedOccurrence(optional_reads)
    child.name = "Child:1"
    child.fullPathName = "Parent:1+Child:1"
    child.entityToken = "tok:occ:child"
    child_children = _ArrayOnlyOccurrences([])
    child.childOccurrences = child_children

    parent = _GuardedOccurrence(optional_reads)
    parent.name = "Parent:1"
    parent.fullPathName = "Parent:1"
    parent.entityToken = "tok:occ:parent"
    parent_children = _ArrayOnlyOccurrences([child])
    parent.childOccurrences = parent_children

    root_children = _ArrayOnlyOccurrences([parent])
    root = _GuardedRoot(parent, optional_reads)
    root.occurrences = root_children
    design = type("Design", (), {"rootComponent": root})()

    payload = extract.extract_tree(design)

    assert payload["occurrence_count"] == 2
    assert payload["occurrences"][0]["children"][0]["name"] == "Child:1"
    assert [
        collection.as_array_reads
        for collection in (root_children, parent_children, child_children)
    ] == [1, 1, 1]
    assert all(
        collection.count_reads == 0 and collection.item_reads == 0
        for collection in (root_children, parent_children, child_children)
    )
    assert optional_reads == []


def test_tree_identity_time_budget_returns_explicit_partial_without_sleep(monkeypatch):
    optional_reads = []
    occurrences = []
    for index in range(3):
        occurrence = _GuardedOccurrence(optional_reads)
        occurrence.name = "Slow:{0}".format(index + 1)
        occurrence.fullPathName = occurrence.name
        occurrence.entityToken = "tok:occ:slow:{0}".format(index + 1)
        occurrence.childOccurrences = _ArrayOnlyOccurrences([])
        occurrences.append(occurrence)

    root = _GuardedRoot(occurrences[0], optional_reads)
    root.occurrences = _ArrayOnlyOccurrences(occurrences)
    design = type("Design", (), {"rootComponent": root})()

    # Start at 0, admit the first node at 1 s, then hit the 4 s deadline
    # before the second. No wall-clock sleeping belongs in this contract test.
    ticks = iter((0.0, 1.0, 4.1))
    monkeypatch.setattr(tree, "_monotonic", lambda: next(ticks))

    payload = extract.extract_tree(design)

    assert [node["name"] for node in payload["occurrences"]] == ["Slow:1"]
    assert payload["occurrence_count"] == 1
    assert "bounded partial response" in payload["truncated"]
    assert payload["coverage"] == {
        "complete": False,
        "reason": "identity_time_budget",
        "reported_occurrences": 1,
        "minimum_omitted_occurrences": 2,
        "time_budget_seconds": 4.0,
        "elapsed_ms_at_stop": 4100.0,
    }
    assert payload["warnings"][-1]["where"] == "assembly_tree.identity_budget"
    assert optional_reads == []


def test_tree_counts_preserves_the_existing_optional_summary():
    app, design = fakefusion.build_scenario()
    try:
        bracket = design.rootComponent.occurrences.item(0)
        bracket.bRepBodies.append(_SketchEntity("BRepBody", "tok:body"))

        payload = extract.extract_tree(design, detail="counts")

        assert payload["detail"] == "counts"
        assert payload["total_occurrences"] == 3
        assert payload["occurrences"][0]["contains"]["bodies"] == 1
    finally:
        app.shutdown()


def test_tree_rejects_unknown_detail_as_a_typed_bad_request():
    with pytest.raises(tree.TreeRequestError) as caught:
        extract.extract_tree(object(), detail="everything")
    assert caught.value.code == "bad_request"


def test_timeline_construction_plane_entity_remains_token_addressable():
    plane = type("ConstructionPlane", (fakefusion.Base,), {
        "_TYPE": "adsk::fusion::ConstructionPlane",
        "name": "Plane2",
        "entityToken": "tok:plane:2",
        "assemblyContext": None,
    })()
    item = fakefusion.TimelineObject(0, "Plane2", entity=plane)
    design = type("Design", (), {"timeline": fakefusion.Timeline([item])})()

    payload = extract.extract_timeline(design)

    assert payload["items"][0]["entity"] == {
        "type": "ConstructionPlane",
        "name": "Plane2",
        "token": "tok:plane:2",
    }
    assert payload["items"][0]["entity_type"] == "ConstructionPlane"
