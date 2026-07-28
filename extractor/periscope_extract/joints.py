"""Joint, as-built joint and joint-origin extraction.

Joints expose health directly (`healthState` + `errorOrWarningMessage`);
as-built joints do not on this Fusion build, so their health is derived from the
owning timeline object and labelled as such. That asymmetry is real and gets
reported rather than papered over.
"""

from . import refs
from . import safe
from .enums import (
    JOINT_DIRECTIONS,
    JOINT_GEOMETRY_TYPES,
    JOINT_KEY_POINTS,
    JOINT_TYPES,
)


def extract_joints(design):
    collector = safe.Collector()
    root = safe.get(design, "rootComponent", collector=collector)
    units = safe.get(design, "unitsManager", collector=collector)

    sources = {
        "allJoints": safe.get(root, "allJoints", collector=collector),
        "allAsBuiltJoints": safe.get(root, "allAsBuiltJoints", collector=collector),
        "allJointOrigins": safe.get(root, "allJointOrigins", collector=collector),
    }
    joints, joints_complete = _collect(
        sources["allJoints"], "allJoints", "joint",
        lambda item: _joint(item, units, collector), collector,
    )
    as_built, as_built_complete = _collect(
        sources["allAsBuiltJoints"], "allAsBuiltJoints",
        "as_built_joint", lambda item: _as_built_joint(item, collector), collector,
    )
    origins, origins_complete = _collect(
        sources["allJointOrigins"], "allJointOrigins",
        "joint_origin", lambda item: _joint_origin(item, units, collector), collector,
    )
    unavailable = [name for name, collection in sources.items() if collection is None]
    collection_complete = {
        "allJoints": joints_complete,
        "allAsBuiltJoints": as_built_complete,
        "allJointOrigins": origins_complete,
    }
    incomplete = [
        name for name, complete in collection_complete.items()
        if sources[name] is not None and not complete
    ]

    payload = {
        "joints": joints,
        "as_built_joints": as_built,
        "joint_origins": origins,
        "counts": {
            "joints": len(joints),
            "as_built_joints": len(as_built),
            "joint_origins": len(origins),
        },
        "unhealthy": _unhealthy_summary(joints + as_built + origins),
        "coverage": {
            "complete": not unavailable and not incomplete,
            "unavailable": unavailable,
            "incomplete": incomplete,
        },
    }
    if collector.warnings:
        payload["warnings"] = collector.as_list()
    return payload


def _collect(collection, where, kind, shape, collector):
    """Walk a collection, shaping each item and never losing the list to one bad entry.

    Three outcomes per item: a normal node, an inline error node when shaping
    raised, or an explicit "unreadable" node when every property read failed
    silently. The third case matters -- an entity whose reads all fail produces
    an empty-looking node otherwise, which is indistinguishable from a real
    entity that happens to have no name.
    """
    out = []
    warnings_before = safe.mark(collector)
    for item in safe.iterate(collection, collector, where):
        since = safe.mark(collector)
        try:
            node = shape(item)
        except Exception as exc:  # noqa: BLE001
            out.append(safe.error_node(kind, exc))
            continue
        if not safe.is_identifiable(node):
            node = safe.unreadable_node(kind, item, collector, since)
        out.append(node)
    collection_warnings = collector.warnings[warnings_before:]
    incomplete = any(
        warning.get("where") == "{0}.__iter__".format(where)
        or warning.get("where", "").startswith("{0}.item(".format(where))
        for warning in collection_warnings
    )
    return out, not incomplete


def _joint(joint, units, collector):
    node = {
        "name": safe.get_str(joint, "name", collector=collector),
        "token": safe.get_str(joint, "entityToken", collector=collector),
        "type": "joint",
        "occurrence_one": refs.occurrence_ref(
            safe.get(joint, "occurrenceOne", collector=collector), collector
        ),
        "occurrence_two": refs.occurrence_ref(
            safe.get(joint, "occurrenceTwo", collector=collector), collector
        ),
        "is_suppressed": safe.get_bool(joint, "isSuppressed", None, collector),
        "is_locked": safe.get_bool(joint, "isLocked", None, collector),
        "is_flipped": safe.get_bool(joint, "isFlipped", None, collector),
        "is_light_bulb_on": safe.get_bool(joint, "isLightBulbOn", None, collector),
        "is_visible": safe.get_bool(joint, "isVisible", None, collector),
        "parent_component": safe.get_str(
            safe.get(joint, "parentComponent", collector=collector), "name", collector=collector
        ),
    }

    health = refs.health_of(joint, collector)
    if health:
        node["health"] = health

    motion = safe.get(joint, "jointMotion", collector=collector)
    node["motion"] = _motion(motion, units, collector)

    offsets = safe.prune({
        "offset": refs.parameter_value(
            safe.get(joint, "offset", collector=collector), units, collector
        ),
        "offset_x": refs.parameter_value(
            safe.get(joint, "offsetX", collector=collector), units, collector
        ),
        "offset_y": refs.parameter_value(
            safe.get(joint, "offsetY", collector=collector), units, collector
        ),
        "angle": refs.parameter_value(
            safe.get(joint, "angle", collector=collector), units, collector, angle=True
        ),
    })
    if offsets:
        node["offsets"] = offsets

    node["geometry_one"] = _joint_geometry(
        safe.get(joint, "geometryOrOriginOne", collector=collector), collector
    )
    node["geometry_two"] = _joint_geometry(
        safe.get(joint, "geometryOrOriginTwo", collector=collector), collector
    )

    # A joint can also carry geometric relationships (the same objects assembly
    # constraints use), which is where an inferred joint's mate/angle detail lives.
    relationships = _relationships(
        safe.get(joint, "geometricRelationships", collector=collector), units, collector
    )
    if relationships:
        node["relationships"] = relationships

    timeline_obj = safe.get(joint, "timelineObject", collector=collector)
    node["timeline_index"] = safe.get_num(timeline_obj, "index", None, collector)

    return safe.prune(node)


def _as_built_joint(joint, collector):
    node = {
        "name": safe.get_str(joint, "name", collector=collector),
        "token": safe.get_str(joint, "entityToken", collector=collector),
        "type": "as_built_joint",
        "occurrence_one": refs.occurrence_ref(
            safe.get(joint, "occurrenceOne", collector=collector), collector
        ),
        "occurrence_two": refs.occurrence_ref(
            safe.get(joint, "occurrenceTwo", collector=collector), collector
        ),
        "is_suppressed": safe.get_bool(joint, "isSuppressed", None, collector),
        "is_light_bulb_on": safe.get_bool(joint, "isLightBulbOn", None, collector),
        "is_visible": safe.get_bool(joint, "isVisible", None, collector),
        "parent_component": safe.get_str(
            safe.get(joint, "parentComponent", collector=collector), "name", collector=collector
        ),
        "geometry": _joint_geometry(safe.get(joint, "geometry", collector=collector), collector),
    }
    # AsBuiltJoint has no healthState of its own on this build; health_of falls
    # back to the timeline object and tags the answer with source="timeline".
    health = refs.health_of(joint, collector)
    if health:
        node["health"] = health
    node["motion"] = _motion(safe.get(joint, "jointMotion", collector=collector), None, collector)
    timeline_obj = safe.get(joint, "timelineObject", collector=collector)
    node["timeline_index"] = safe.get_num(timeline_obj, "index", None, collector)
    return safe.prune(node)


def _joint_origin(origin, units, collector):
    node = {
        "name": safe.get_str(origin, "name", collector=collector),
        "token": safe.get_str(origin, "entityToken", collector=collector),
        "type": "joint_origin",
        "parent_component": safe.get_str(
            safe.get(origin, "parentComponent", collector=collector), "name", collector=collector
        ),
        "occurrence_path": safe.get_str(
            safe.get(origin, "assemblyContext", collector=collector),
            "fullPathName", collector=collector,
        ),
        "is_flipped": safe.get_bool(origin, "isFlipped", None, collector),
        "is_light_bulb_on": safe.get_bool(origin, "isLightBulbOn", None, collector),
        "geometry": _joint_geometry(safe.get(origin, "geometry", collector=collector), collector),
        "offsets": safe.prune({
            "x": refs.parameter_value(safe.get(origin, "offsetX", collector=collector), units, collector),
            "y": refs.parameter_value(safe.get(origin, "offsetY", collector=collector), units, collector),
            "z": refs.parameter_value(safe.get(origin, "offsetZ", collector=collector), units, collector),
            "angle": refs.parameter_value(
                safe.get(origin, "angle", collector=collector), units, collector, angle=True
            ),
        }) or None,
    }
    health = refs.health_of(origin, collector)
    if health:
        node["health"] = health
    return safe.prune(node)


def _motion(motion, units, collector):
    """Joint motion, flattened per joint type.

    Each motion subclass carries different properties; reading them
    defensively means an unfamiliar subclass yields its type and nothing else
    rather than an exception.
    """
    if motion is None:
        # Null for inferred joints, which is a fact about the joint rather than
        # a failure to read it.
        return None
    joint_type = safe.enum_name(JOINT_TYPES, safe.get(motion, "jointType", None, collector))
    block = {"type": joint_type}

    # Every read below is a subtype probe: a RigidJointMotion has no
    # rotationAxis, a RevoluteJointMotion has no slideDirection. Passing the
    # collector here would emit a warning for every joint in the design, which
    # is how a warnings list becomes noise nobody reads.
    rotation_axis = safe.get(motion, "rotationAxis")
    if rotation_axis is not None:
        block["rotation_axis"] = safe.enum_name(JOINT_DIRECTIONS, rotation_axis)
        block["rotation_axis_vector"] = refs.vector3d(safe.get(motion, "rotationAxisVector"))
        block["rotation_value_rad"] = safe.get_num(motion, "rotationValue")
        block["rotation_limits"] = _limits(safe.get(motion, "rotationLimits"))

    slide_direction = safe.get(motion, "slideDirection")
    if slide_direction is not None:
        block["slide_direction"] = safe.enum_name(JOINT_DIRECTIONS, slide_direction)
        block["slide_direction_vector"] = refs.vector3d(safe.get(motion, "slideDirectionVector"))
        block["slide_value_cm"] = safe.get_num(motion, "slideValue")
        block["slide_limits"] = _limits(safe.get(motion, "slideLimits"))

    # Planar and ball joints use their own property names.
    for prop, key in (
        ("normalDirection", "normal_direction"),
        ("primarySlideDirection", "primary_slide_direction"),
        ("pitchDirection", "pitch_direction"),
        ("yawDirection", "yaw_direction"),
    ):
        value = safe.get(motion, prop)
        if value is not None:
            block[key] = safe.enum_name(JOINT_DIRECTIONS, value)

    return safe.prune(block)


def _limits(limits):
    if limits is None:
        return None
    block = safe.prune({
        "minimum_enabled": safe.get_bool(limits, "isMinimumValueEnabled"),
        "minimum": safe.get_num(limits, "minimumValue"),
        "maximum_enabled": safe.get_bool(limits, "isMaximumValueEnabled"),
        "maximum": safe.get_num(limits, "maximumValue"),
        "rest_enabled": safe.get_bool(limits, "isRestValueEnabled"),
        "rest": safe.get_num(limits, "restValue"),
    })
    # All-disabled limits are noise; only report them when something is on.
    if not any(block.get(key) for key in ("minimum_enabled", "maximum_enabled", "rest_enabled")):
        return None
    return block


def _joint_geometry(geometry, collector):
    """Handles both JointGeometry and JointOrigin, which `geometryOrOriginOne` may return."""
    if geometry is None:
        return None
    kind = safe.short_type(geometry)
    if kind == "JointOrigin":
        return safe.prune({
            "kind": "joint_origin",
            "name": safe.get_str(geometry, "name", collector=collector),
            "token": safe.get_str(geometry, "entityToken", collector=collector),
        })
    block = {
        "kind": "joint_geometry",
        "geometry_type": safe.enum_name(
            JOINT_GEOMETRY_TYPES, safe.get(geometry, "geometryType", None, collector)
        ),
        "key_point": safe.enum_name(
            JOINT_KEY_POINTS, safe.get(geometry, "keyPointType", None, collector)
        ),
        "entity_one": refs.entity_ref(safe.get(geometry, "entityOne", collector=collector), collector),
        "entity_two": refs.entity_ref(safe.get(geometry, "entityTwo", collector=collector), collector),
        "origin_cm": refs.point3d(safe.get(geometry, "origin", collector=collector), collector),
    }
    return safe.prune(block)


def _relationships(relationships, units, collector):
    from .constraints import relationship_node

    out = []
    for relationship in safe.iterate(relationships, collector, "geometricRelationships"):
        try:
            out.append(relationship_node(relationship, units, collector))
        except Exception as exc:  # noqa: BLE001
            out.append(safe.error_node("geometric_relationship", exc))
    return out


def _unhealthy_summary(items):
    """Pre-computed so the LLM does not have to filter a long list to answer
    'which ones are in error?' -- the canonical question this product exists for."""
    out = []
    for item in items:
        health = item.get("health") if isinstance(item, dict) else None
        if not health or health.get("is_healthy", True):
            continue
        out.append(safe.prune({
            "name": item.get("name"),
            "type": item.get("type"),
            "token": item.get("token"),
            "state": health.get("state"),
            "message": health.get("message"),
        }))
    return out
