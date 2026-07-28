"""Assembly constraint extraction -- Fusion's "Assemble > Joint/Constrain Components".

This is the module the whole project was commissioned for. The motivating bug
was an Align constraint with a distance offset between two rigid groups failing
with "The selected geometry conflicts with previous selections in the table or
previous constraints in the timeline", and the question PERISCOPE has to answer
is *which* constraint conflicts with *which*.

## What the API actually exposes (Fusion 2704.1.36)

`Component.assemblyConstraints` / `Component.allAssemblyConstraints` return
`AssemblyConstraint` objects carrying `name`, `entityToken`, `isSuppressed`,
`healthState`, `errorOrWarningMessage`, `timelineObject` and a collection of
`GeometricRelationship` objects.

Each `GeometricRelationship` carries the detail that matters:
  * `isMate`    -- True for a mate (distance) relationship, False for an angle
  * `offsetOrAngle` -> ModelParameter with value, expression and unit
  * `entityOne` / `entityTwo` -- the constrained geometry
  * `isFlipped`, `isSuppressed`, `angleReferenceEntity`

## The honest gap

Fusion's UI groups these under the labels Align, Angle, Center and Tangent. The
API does **not** expose that label. It exposes `isMate` plus the geometry types,
from which the UI category can usually be inferred but not read. So every
relationship reports `kind` (mate/angle -- read from the API) and, separately,
`inferred_ui_kind` with an explicit `inferred: true` marker. An LLM must be able
to tell "Fusion says this is a mate" from "PERISCOPE guessed this is a Center
constraint", and a payload that blurred the two would be this project's most
likely way of quietly lying to its user.
"""

from . import refs
from . import safe

# What get_constraints reports about its own limits. Returned on every call,
# including the empty one -- "no constraints exist" and "PERISCOPE cannot see
# constraints" must never look the same.
COVERAGE = {
    "source": "Component.allAssemblyConstraints (adsk.fusion.AssemblyConstraint)",
    "reads": [
        "name (as shown in the browser)",
        "entityToken",
        "healthState + errorOrWarningMessage",
        "isSuppressed, isLightBulbOn, isVisible",
        "timeline position",
        "per-relationship: mate-vs-angle, offset/angle value + expression + unit, "
        "flipped, suppressed, both constrained entities",
    ],
    "cannot_read": [
        "Fusion's UI category label (Align / Angle / Center / Tangent) is not exposed "
        "by the API. `kind` is read from the API (mate or angle); `inferred_ui_kind` "
        "is PERISCOPE's guess from the geometry types and is marked as inferred.",
    ],
    "note": (
        "An empty `constraints` list means this design genuinely has no assembly "
        "constraints -- it does not mean PERISCOPE failed to find them. Joints and "
        "rigid groups are reported separately by get_joints and get_rigid_groups."
    ),
}


def extract_constraints(design):
    collector = safe.Collector()
    root = safe.get(design, "rootComponent", collector=collector)
    units = safe.get(design, "unitsManager", collector=collector)

    raw = safe.get(root, "allAssemblyConstraints", None, collector)
    if raw is None:
        # The property is absent on this build: a real capability gap, and the
        # one case where an empty answer would be a lie.
        return {
            "constraints": [],
            "coverage": dict(
                COVERAGE,
                supported=False,
                reason=(
                    "This Fusion build does not expose Component.allAssemblyConstraints, "
                    "so PERISCOPE cannot see assembly constraints at all. This is a "
                    "capability gap, not an empty design."
                ),
            ),
            "warnings": collector.as_list(),
        }

    constraints = []
    for constraint in safe.iterate(raw, collector, "allAssemblyConstraints"):
        since = safe.mark(collector)
        try:
            node = _constraint(constraint, units, collector)
        except Exception as exc:  # noqa: BLE001
            constraints.append(safe.error_node("assembly_constraint", exc))
            continue
        if not safe.is_identifiable(node):
            node = safe.unreadable_node("assembly_constraint", constraint, collector, since)
        constraints.append(node)

    payload = {
        "constraints": constraints,
        "count": len(constraints),
        "unhealthy": _unhealthy(constraints),
        "coverage": dict(COVERAGE, supported=True),
    }
    if collector.warnings:
        payload["warnings"] = collector.as_list()
    return payload


def _constraint(constraint, units, collector):
    node = {
        "name": safe.get_str(constraint, "name", collector=collector),
        "token": safe.get_str(constraint, "entityToken", collector=collector),
        "type": "assembly_constraint",
        "is_suppressed": safe.get_bool(constraint, "isSuppressed", None, collector),
        "is_light_bulb_on": safe.get_bool(constraint, "isLightBulbOn", None, collector),
        "is_visible": safe.get_bool(constraint, "isVisible", None, collector),
        "parent_component": safe.get_str(
            safe.get(constraint, "parentComponent", collector=collector), "name", collector=collector
        ),
        "occurrence_path": safe.get_str(
            safe.get(constraint, "assemblyContext", collector=collector),
            "fullPathName", collector=collector,
        ),
    }

    health = refs.health_of(constraint, collector)
    if health:
        node["health"] = health

    timeline_obj = safe.get(constraint, "timelineObject", collector=collector)
    node["timeline_index"] = safe.get_num(timeline_obj, "index", None, collector)

    relationships = []
    for relationship in safe.iterate(
        safe.get(constraint, "geometricRelationships", collector=collector),
        collector, "geometricRelationships",
    ):
        try:
            relationships.append(relationship_node(relationship, units, collector))
        except Exception as exc:  # noqa: BLE001
            relationships.append(safe.error_node("geometric_relationship", exc))
    node["relationships"] = relationships
    node["relationship_count"] = len(relationships)

    # The occurrences a constraint actually couples. Fusion does not expose this
    # directly on AssemblyConstraint, but each constrained entity carries its
    # assembly context, and "which two things does this hold together" is the
    # first question anyone asks of a constraint.
    involved = []
    for relationship in relationships:
        if not isinstance(relationship, dict):
            continue
        for key in ("entity_one", "entity_two"):
            entity = relationship.get(key) or {}
            path = entity.get("occurrence_path") or entity.get("path")
            if path and path not in involved:
                involved.append(path)
    if involved:
        node["involves_occurrences"] = involved

    return safe.prune(node)


def relationship_node(relationship, units, collector):
    """Shape one GeometricRelationship. Shared with joints, which also carry these."""
    is_mate = safe.get_bool(relationship, "isMate", None, collector)
    entity_one = safe.get(relationship, "entityOne", collector=collector)
    entity_two = safe.get(relationship, "entityTwo", collector=collector)

    node = {
        "name": safe.get_str(relationship, "name", collector=collector) or None,
        # Read straight from the API: mate (a distance relationship) or angle.
        "kind": None if is_mate is None else ("mate" if is_mate else "angle"),
        "is_flipped": safe.get_bool(relationship, "isFlipped", None, collector),
        "is_suppressed": safe.get_bool(relationship, "isSuppressed", None, collector),
        "is_temporary": safe.get_bool(relationship, "isTemporary", None, collector),
        "entity_one": refs.entity_ref(entity_one, collector),
        "entity_two": refs.entity_ref(entity_two, collector),
    }

    # The Distance Offset from the motivating bug report lives here.
    parameter = safe.get(relationship, "offsetOrAngle", collector=collector)
    value = refs.parameter_value(parameter, units, collector, angle=(is_mate is False))
    if value is not None:
        node["offset_or_angle"] = value
    else:
        # Only populated while a constraint is being *created*; on an existing
        # constraint the API documents this as null. Reported anyway when
        # present, because an unexpected value here is diagnostic.
        raw_value = refs.value_input_summary(
            safe.get(relationship, "offsetOrAngleValue", collector=collector), collector
        )
        if raw_value:
            node["offset_or_angle_input"] = raw_value

    reference = safe.get(relationship, "angleReferenceEntity", collector=collector)
    if reference is not None:
        node["angle_reference"] = refs.entity_ref(reference, collector)

    inferred = _infer_ui_kind(is_mate, entity_one, entity_two, node.get("offset_or_angle"))
    if inferred:
        node["inferred_ui_kind"] = inferred

    return safe.prune(node)


def _infer_ui_kind(is_mate, entity_one, entity_two, offset):
    """Guess Fusion's UI label, and say plainly that it is a guess.

    The API gives us mate-vs-angle and the geometry; the Align/Center/Tangent
    distinction the user sees in the dialog is a UI construct layered on top.
    Everything returned here is marked `inferred: true`.
    """
    if is_mate is None:
        return None
    if not is_mate:
        return {"label": "Angle", "inferred": True, "basis": "isMate is False"}

    one = safe.short_type(entity_one) or ""
    two = safe.short_type(entity_two) or ""
    surface_one = _surface_kind(entity_one)
    surface_two = _surface_kind(entity_two)

    has_offset = bool(offset and offset.get("value"))
    basis_bits = ["isMate is True", "entities: {0} + {1}".format(one or "?", two or "?")]
    if surface_one or surface_two:
        basis_bits.append("surfaces: {0} + {1}".format(surface_one or "?", surface_two or "?"))

    if surface_one == "cylinder" and surface_two == "cylinder":
        label = "Center (concentric)"
    elif "cylinder" in (surface_one, surface_two) and "plane" in (surface_one, surface_two):
        label = "Tangent"
    elif surface_one == "plane" and surface_two == "plane":
        label = "Align with offset" if has_offset else "Align"
    else:
        label = "Align/Mate"
    return {"label": label, "inferred": True, "basis": "; ".join(basis_bits)}


def _surface_kind(entity):
    """Classify a BRepFace's underlying surface, if it is one.

    No collector: most constrained entities are not faces, and `geometry`
    legitimately does not exist on an edge or a construction plane.
    """
    if entity is None:
        return None
    geometry = safe.get(entity, "geometry")
    kind = safe.short_type(geometry)
    if not kind:
        return None
    lowered = kind.lower()
    for name in ("plane", "cylinder", "cone", "sphere", "torus"):
        if name in lowered:
            return name
    return lowered


def _unhealthy(constraints):
    out = []
    for constraint in constraints:
        if not isinstance(constraint, dict):
            continue
        health = constraint.get("health")
        if not health or health.get("is_healthy", True):
            continue
        out.append(safe.prune({
            "name": constraint.get("name"),
            "token": constraint.get("token"),
            "state": health.get("state"),
            "message": health.get("message"),
            "involves_occurrences": constraint.get("involves_occurrences"),
        }))
    return out
