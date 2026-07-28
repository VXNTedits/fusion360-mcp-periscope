"""Extractor shaping tests against the fake scenario.

These do not prove the Fusion API behaves as expected -- `probe_api` against a
live session does that. What they prove is that given the API surface the stubs
document, PERISCOPE produces the payload it promises, and specifically that the
claims most likely to be quiet lies are true:

  * an unhealthy constraint is reported as unhealthy, with Fusion's own wording;
  * an empty result is distinguishable from an unreadable one;
  * an entity that raises degrades to an inline error node instead of killing
    the payload;
  * inferred fields are marked as inferred.
"""

import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "extractor"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import periscope_extract as extract  # noqa: E402
import fakefusion  # noqa: E402
from periscope_extract import refs  # noqa: E402


@pytest.fixture(scope="module")
def scenario():
    app, design = fakefusion.build_scenario()
    yield app, design
    app.shutdown()


# -- session ----------------------------------------------------------------


def test_resolve_design_prefers_active_document(scenario):
    app, design = scenario
    resolved, note = extract.resolve_design(app, None)
    assert resolved is design
    assert "Active document" in note


def test_resolve_design_by_name(scenario):
    app, design = scenario
    resolved, note = extract.resolve_design(app, "PeriscopeTest")
    assert resolved is design
    assert "PeriscopeTest" in note


def test_resolve_design_unknown_name_lists_what_is_open(scenario):
    app, _ = scenario
    resolved, note = extract.resolve_design(app, "NoSuchDocument")
    assert resolved is None
    # The failure has to be actionable, not just negative.
    assert "PeriscopeTest v3" in note


def test_resolve_non_design_document_says_so(scenario):
    app, _ = scenario
    resolved, note = extract.resolve_design(app, "SomeDrawing")
    assert resolved is None
    assert "not a Fusion Design" in note


def test_session_reports_documents_and_units(scenario):
    app, _ = scenario
    payload = extract.extract_session(app)
    names = {d["name"] for d in payload["documents"]}
    assert names == {"PeriscopeTest v3", "SomeDrawing"}
    assert payload["design"]["design_type"] == "parametric"
    assert payload["design"]["units"]["internal"] == "cm"


def test_health_snapshot_is_cheap_and_answers_without_walking(scenario):
    app, _ = scenario
    snapshot = extract.health_snapshot(app)
    assert snapshot["has_design"] is True
    assert snapshot["active_document"] == "PeriscopeTest v3"
    assert snapshot["timeline_count"] == 8


# -- tree -------------------------------------------------------------------


def test_tree_reports_grounded_flags_and_paths(scenario):
    _, design = scenario
    payload = extract.extract_tree(design)
    top = {node["name"]: node for node in payload["occurrences"]}
    assert set(top) == {"Bracket:1", "Plate:1"}
    assert top["Bracket:1"]["is_grounded"] is True
    assert top["Plate:1"]["is_grounded"] is False
    child = top["Bracket:1"]["children"][0]
    assert child["path"] == "Bracket:1/Bolt:1"
    assert child["depth"] == 2


def test_tree_depth_limit_says_what_it_omitted(scenario):
    _, design = scenario
    payload = extract.extract_tree(design, max_depth=1)
    bracket = next(n for n in payload["occurrences"] if n["name"] == "Bracket:1")
    assert "children" not in bracket
    assert bracket["children_omitted"] == 1
    assert "cut off at depth 1" in payload["truncated"]


# -- joints -----------------------------------------------------------------


def test_joints_shape_and_motion(scenario):
    _, design = scenario
    payload = extract.extract_joints(design)
    joint = next(j for j in payload["joints"] if j.get("name") == "Rev1")
    assert joint["motion"]["type"] == "revolute"
    assert joint["occurrence_one"]["path"] == "Bracket:1"
    assert joint["occurrence_two"]["path"] == "Plate:1"
    assert joint["health"]["state"] == "healthy"
    assert joint["offsets"]["offset"]["expression"] == "0.5"


def test_a_hostile_entity_becomes_an_error_node_not_a_failure(scenario):
    _, design = scenario
    payload = extract.extract_joints(design)
    # The fixture's Hostile object raises on every attribute read. Because
    # safe.get never propagates, that would otherwise yield an empty-looking
    # node -- indistinguishable from a real joint with no name. It must instead
    # say plainly that nothing could be read, and carry the underlying failures.
    errors = [j for j in payload["joints"] if "error" in j]
    assert len(errors) == 1
    assert errors[0]["error"] == "Nothing on this joint could be read from the Fusion API."
    assert any("simulated Fusion API failure" in f for f in errors[0]["failures"])
    # ...and the healthy joint still came through.
    assert any(j.get("name") == "Rev1" for j in payload["joints"])


def test_unknown_joint_health_is_not_reported_as_healthy():
    app, design = fakefusion.build_scenario()
    try:
        design.rootComponent.allJoints[0].healthState = 5
        payload = extract.extract_joints(design)
        joint = next(j for j in payload["joints"] if j.get("name") == "Rev1")
        assert joint["health"]["state"] == "unknown"
        assert joint["health"]["is_healthy"] is None
        assert any(item.get("name") == "Rev1" for item in payload["unhealthy"])
    finally:
        app.shutdown()


def test_unreadable_joint_health_is_explicit_and_actionable():
    class BadHealth(fakefusion.Base):
        _TYPE = "adsk::fusion::Joint"
        name = "UnreadableHealth"
        entityToken = "tok:joint:unreadable"

        @property
        def healthState(self):
            raise RuntimeError("health proxy failed")

    class Design:
        rootComponent = type("Root", (), {
            "allJoints": [BadHealth()],
            "allAsBuiltJoints": [],
            "allJointOrigins": [],
        })()
        unitsManager = None

    payload = extract.extract_joints(Design())
    joint = payload["joints"][0]
    assert joint["health"]["state"] == "unreadable"
    assert joint["health"]["is_healthy"] is None
    assert "could not return" in joint["health"]["reason"]
    assert payload["unhealthy"][0]["state"] == "unreadable"
    assert any("healthState" in warning["where"] for warning in payload["warnings"])


def test_unreadable_joint_collection_is_not_reported_as_empty():
    class Root:
        allAsBuiltJoints = []
        allJointOrigins = []

        @property
        def allJoints(self):
            raise RuntimeError("joint collection failed")

    class Design:
        rootComponent = Root()
        unitsManager = None

    payload = extract.extract_joints(Design())
    assert payload["joints"] == []
    assert payload["coverage"] == {
        "complete": False,
        "unavailable": ["allJoints"],
        "incomplete": [],
    }


def test_joint_collection_item_failure_marks_coverage_incomplete():
    class FailingCollection:
        count = 1

        def item(self, _index):
            raise RuntimeError("joint item failed")

    class Design:
        rootComponent = type("Root", (), {
            "allJoints": FailingCollection(),
            "allAsBuiltJoints": [],
            "allJointOrigins": [],
        })()
        unitsManager = None

    payload = extract.extract_joints(Design())
    assert payload["joints"] == []
    assert payload["coverage"]["complete"] is False
    assert payload["coverage"]["incomplete"] == ["allJoints"]


# -- rigid groups -----------------------------------------------------------


def test_rigid_groups_list_members(scenario):
    _, design = scenario
    payload = extract.extract_rigid_groups(design)
    groups = {g["name"]: g for g in payload["rigid_groups"]}
    assert set(groups) == {"RigidGroup1", "RigidGroup2"}
    assert {m["path"] for m in groups["RigidGroup1"]["members"]} == {"Bracket:1", "Plate:1"}


def test_rigid_groups_surface_shared_members(scenario):
    _, design = scenario
    payload = extract.extract_rigid_groups(design)
    shared = {entry["occurrence_path"]: entry["in_groups"] for entry in payload["shared_members"]}
    assert shared == {"Plate:1": ["RigidGroup1", "RigidGroup2"]}


def test_rigid_group_flags_grounded_member(scenario):
    _, design = scenario
    payload = extract.extract_rigid_groups(design)
    group = next(g for g in payload["rigid_groups"] if g["name"] == "RigidGroup1")
    assert group["contains_grounded"] == ["Bracket:1"]


def test_rigid_group_health_falls_back_to_timeline_and_says_so(scenario):
    _, design = scenario
    payload = extract.extract_rigid_groups(design)
    group = next(g for g in payload["rigid_groups"] if g["name"] == "RigidGroup2")
    assert group["health"]["state"] == "warning"
    assert group["health"]["source"] == "timeline"
    assert "already fixed" in group["health"]["message"]


def test_unreadable_rigid_group_collection_is_not_reported_as_empty():
    class Root:
        @property
        def allRigidGroups(self):
            raise RuntimeError("rigid group collection failed")

    class Design:
        rootComponent = Root()

    payload = extract.extract_rigid_groups(Design())
    assert payload["rigid_groups"] == []
    assert payload["supported"] is False
    assert "could not return" in payload["note"]


# -- assembly constraints (the point of the project) -------------------------


def test_constraints_report_health_with_fusions_own_wording(scenario):
    _, design = scenario
    payload = extract.extract_constraints(design)
    bad = next(c for c in payload["constraints"] if c["name"] == "Align1")
    assert bad["health"]["state"] == "error"
    assert "conflicts with previous selections" in bad["health"]["message"]
    assert bad["health"]["is_healthy"] is False


def test_constraints_prefilter_unhealthy(scenario):
    _, design = scenario
    payload = extract.extract_constraints(design)
    assert [u["name"] for u in payload["unhealthy"]] == ["Align1"]


def test_constraint_reports_offset_with_expression(scenario):
    _, design = scenario
    payload = extract.extract_constraints(design)
    bad = next(c for c in payload["constraints"] if c["name"] == "Align1")
    relationship = bad["relationships"][0]
    assert relationship["kind"] == "mate"
    assert relationship["offset_or_angle"]["expression"] == "12.5 mm"
    assert relationship["offset_or_angle"]["value"] == 1.25
    assert relationship["offset_or_angle"]["internal_unit"] == "cm"


def test_inferred_ui_kind_is_marked_as_inferred(scenario):
    _, design = scenario
    payload = extract.extract_constraints(design)
    align = next(c for c in payload["constraints"] if c["name"] == "Align1")
    inferred = align["relationships"][0]["inferred_ui_kind"]
    assert inferred["inferred"] is True
    assert inferred["label"] == "Align with offset"

    centre = next(c for c in payload["constraints"] if c["name"] == "Center1")
    assert centre["relationships"][0]["inferred_ui_kind"]["label"] == "Center (concentric)"


def test_constraint_names_the_occurrences_it_couples(scenario):
    _, design = scenario
    payload = extract.extract_constraints(design)
    align = next(c for c in payload["constraints"] if c["name"] == "Align1")
    assert set(align["involves_occurrences"]) == {"Bracket:1", "Plate:1"}


def test_coverage_block_is_always_present_and_honest(scenario):
    _, design = scenario
    payload = extract.extract_constraints(design)
    coverage = payload["coverage"]
    assert coverage["supported"] is True
    assert any("Align / Angle / Center / Tangent" in c for c in coverage["cannot_read"])


def test_missing_api_is_distinguishable_from_an_empty_design(scenario):
    """The single most likely way this project could quietly lie to its user."""
    _, design = scenario

    class NoConstraintSupport:
        rootComponent = type("Root", (), {"allAssemblyConstraints": None})()
        unitsManager = None

    payload = extract.extract_constraints(NoConstraintSupport())
    assert payload["constraints"] == []
    assert payload["coverage"]["supported"] is False
    assert "capability gap" in payload["coverage"]["reason"]


# -- timeline, parameters, selection ----------------------------------------


def test_timeline_prefilters_unhealthy_and_suppressed(scenario):
    _, design = scenario
    payload = extract.extract_timeline(design)
    assert payload["count"] == 8
    assert {i["name"] for i in payload["unhealthy"]} == {"RigidGroup2", "Align1"}
    assert [i["name"] for i in payload["suppressed"]] == ["Fillet1"]


def test_unreadable_timeline_count_is_not_reported_as_zero():
    class Timeline:
        markerPosition = 0

        @property
        def count(self):
            raise RuntimeError("timeline count failed")

        def __len__(self):
            raise RuntimeError("timeline length failed")

    class Design:
        timeline = Timeline()

    payload = extract.extract_timeline(Design())
    assert payload["supported"] is False
    assert payload["count"] is None
    assert payload["items"] == []
    assert "could not read" in payload["note"]


def test_unreadable_timeline_item_is_kept_inline_and_prefiltered():
    class Timeline:
        count = 1
        markerPosition = 0

        def item(self, _index):
            raise RuntimeError("timeline item failed")

    class Design:
        timeline = Timeline()

    payload = extract.extract_timeline(Design())
    assert payload["supported"] is True
    assert payload["items"][0]["health"] == "unreadable"
    assert payload["items"][0]["is_healthy"] is None
    assert payload["unhealthy"] == payload["items"]


def test_unreadable_timeline_health_is_not_reported_as_healthy():
    class Item:
        index = 0
        name = "UnreadableHealth"
        errorOrWarningMessage = ""
        isSuppressed = False
        isRolledBack = False
        isGroup = False
        parentGroup = None
        entity = None

        @property
        def healthState(self):
            raise RuntimeError("timeline health failed")

    class Design:
        timeline = fakefusion.Timeline([Item()])

    payload = extract.extract_timeline(Design())
    item = payload["items"][0]
    assert item["health"] == "unreadable"
    assert item["is_healthy"] is None
    assert payload["unhealthy"] == [item]


def test_parameters_split_user_from_model(scenario):
    _, design = scenario
    payload = extract.extract_parameters(design)
    assert {p["name"] for p in payload["user_parameters"]} == {"plate_thickness", "bolt_dia"}
    assert {p["name"] for p in payload["model_parameters"]} == {"d12"}
    thickness = payload["user_parameters"][0]
    assert thickness["expression"] == "6 mm"
    assert thickness["display"] == "6.00 mm"


def test_unitless_parameter_is_not_formatted_as_a_length():
    class Units:
        calls = 0

        def formatValue(self, *_args):
            self.calls += 1
            return "wrong length"

    units = Units()
    value = refs.parameter_value(
        fakefusion.Parameter("count", 3.0, expression="3", unit=""), units
    )
    assert value["unit"] == ""
    assert "display" not in value
    assert "internal_unit" not in value
    assert units.calls == 0


def test_selection_reports_entity_and_geometry(scenario):
    app, _ = scenario
    payload = extract.extract_selection(app)
    assert payload["count"] == 1
    entry = payload["selection"][0]
    assert entry["type"] == "BRepFace"
    assert entry["geometry_type"] == "Plane"
    assert entry["occurrence"]["path"] == "Plate:1"


# -- viewport ---------------------------------------------------------------


def test_viewport_capture_scales_and_embeds(scenario):
    app, _ = scenario
    payload = extract.capture_viewport(app)
    assert payload["saved"] is True
    # 1920x1080 native, capped at 1600 on the long edge.
    assert payload["width"] == 1600
    assert payload["height"] == 900
    assert payload["scaled_from_native"] is True
    assert payload["png_base64"].startswith("iVBOR")


def test_viewport_failure_is_explained_not_raised():
    app, _ = fakefusion.build_scenario()
    app.activeViewport = fakefusion.Viewport(fail=True)
    try:
        payload = extract.capture_viewport(app)
        assert payload["saved"] is False
        assert "saveAsImageFile returned False" in payload["error"]
    finally:
        app.shutdown()


# -- probe ------------------------------------------------------------------


def test_probe_reports_what_it_could_and_could_not_reach(scenario):
    app, _ = scenario
    report = extract.probe_api(app)
    assert report["environment"]["has_design"] is True
    assert report["classes"]["Joint"]["status"] == "probed"
    assert report["classes"]["Joint"]["attributes"]["healthState"]["ok"] is True
    # RigidGroup genuinely lacks healthState, and the probe must say so rather
    # than pretend.
    assert report["classes"]["RigidGroup"]["attributes"]["healthState"]["exists"] is False
    assert "RigidGroup.healthState does not exist" in report["summary"]["problems"]


def test_probe_flags_entities_it_had_no_sample_for(scenario):
    app, _ = scenario
    report = extract.probe_api(app)
    assert report["classes"]["AsBuiltJoint"]["status"] == "no_sample"
    assert "AsBuiltJoint" in report["verdict"]
