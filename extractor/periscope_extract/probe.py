"""API-surface self-test.

The spec's Phase 0 exists to answer "does this Fusion build actually expose the
things the extractor assumes?" before any of it is trusted. This module answers
that empirically against the live session: for every property PERISCOPE reads,
it reports whether the attribute exists, what type came back, a truncated sample
value, and the exception if there was one.

Running this once tells us more than a dozen guesses, and it stays in the
product as the thing to run first after a Fusion update -- version drift is the
maintenance story for this project, and this is how the drift gets seen.
"""

import platform
import sys

from . import safe
from .session import resolve_design

# Every attribute the extractor reads, grouped by the class that owns it.
EXPECTED = {
    "Application": [
        "version", "userName", "isOffLine", "hasActiveJobs", "isStartupComplete",
        "activeDocument", "activeProduct", "activeViewport", "documents", "userInterface",
    ],
    "UserInterface": ["activeSelections", "activeWorkspace", "activeCommand"],
    "Document": ["name", "isActive", "isModified", "isSaved", "version", "products"],
    "Design": [
        "rootComponent", "designType", "timeline", "userParameters", "allParameters",
        "unitsManager", "fusionUnitsManager", "activeComponent", "isRootComponentActive",
        "isConfiguredDesign",
    ],
    "UnitsManager": ["internalUnits", "defaultLengthUnits"],
    "Component": [
        "name", "id", "partNumber", "description", "entityToken", "occurrences",
        "allOccurrences", "joints", "asBuiltJoints", "rigidGroups", "assemblyConstraints",
        "allJoints", "allAsBuiltJoints", "allJointOrigins", "allRigidGroups",
        "allAssemblyConstraints", "modelParameters", "revisionId",
    ],
    "Occurrence": [
        "name", "fullPathName", "entityToken", "component", "isGrounded", "isGroundToParent",
        "isLightBulbOn", "isVisible", "isReferencedComponent", "isActive", "isIsolated",
        "childOccurrences", "joints", "rigidGroups", "asBuiltJoints", "bRepBodies",
        "assemblyContext", "timelineObject",
    ],
    "Joint": [
        "name", "entityToken", "healthState", "errorOrWarningMessage", "isSuppressed",
        "isLocked", "isFlipped", "isLightBulbOn", "isVisible", "occurrenceOne",
        "occurrenceTwo", "geometryOrOriginOne", "geometryOrOriginTwo", "jointMotion",
        "offset", "offsetX", "offsetY", "angle", "timelineObject", "parentComponent",
        "geometricRelationships",
    ],
    "AsBuiltJoint": [
        "name", "entityToken", "healthState", "errorOrWarningMessage", "isSuppressed",
        "occurrenceOne", "occurrenceTwo", "geometry", "jointMotion", "timelineObject",
    ],
    "JointOrigin": [
        "name", "entityToken", "geometry", "offsetX", "offsetY", "offsetZ", "angle",
        "isFlipped", "healthState", "timelineObject",
    ],
    "RigidGroup": [
        "name", "entityToken", "occurrences", "isSuppressed", "isVisible", "healthState",
        "errorOrWarningMessage", "timelineObject", "parentComponent",
    ],
    "AssemblyConstraint": [
        "name", "entityToken", "healthState", "errorOrWarningMessage", "isSuppressed",
        "isLightBulbOn", "isVisible", "geometricRelationships", "timelineObject",
        "parentComponent",
    ],
    "GeometricRelationship": [
        "name", "isMate", "isFlipped", "isSuppressed", "isTemporary", "entityOne",
        "entityTwo", "offsetOrAngle", "offsetOrAngleValue", "angleReferenceEntity", "parent",
    ],
    "TimelineObject": [
        "index", "name", "entity", "healthState", "errorOrWarningMessage",
        "isSuppressed", "isRolledBack", "isGroup", "parentGroup",
    ],
    "Parameter": [
        "name", "expression", "value", "unit", "comment", "entityToken", "isFavorite",
        "role", "createdBy",
    ],
    "Viewport": ["width", "height", "camera", "visualStyle"],
    "Selection": ["entity", "point"],
}


def probe_api(app):
    """Walk the live session and report what is actually readable."""
    report = {
        "environment": _environment(app),
        "classes": {},
        "summary": {},
    }

    samples, notes = _collect_samples(app)
    report["samples_found"] = {
        name: (obj is not None) for name, obj in samples.items()
    }
    report["sample_notes"] = notes

    for class_name, attributes in EXPECTED.items():
        instance = samples.get(class_name)
        if instance is None:
            report["classes"][class_name] = {
                "status": "no_sample",
                "note": "No instance of {0} was available in the open design to probe "
                        "against.".format(class_name),
            }
            continue
        report["classes"][class_name] = {
            "status": "probed",
            "object_type": safe.object_type(instance),
            "attributes": {name: _probe_attr(instance, name) for name in attributes},
        }

    report["summary"] = _summarise(report["classes"])
    report["verdict"] = _verdict(report)
    return report


def _environment(app):
    env = {
        "python_version": sys.version.replace("\n", " "),
        "python_executable": sys.executable,
        "platform": platform.platform(),
        "machine": platform.machine(),
        "fusion_version": safe.get_str(app, "version"),
    }
    design, note = resolve_design(app, None)
    env["design_note"] = note
    env["has_design"] = design is not None
    if design is not None:
        units = safe.get(design, "unitsManager")
        # Confirms the cm/radian assumption baked into every numeric field.
        env["internal_units"] = safe.get_str(units, "internalUnits")
        env["default_length_units"] = safe.get_str(units, "defaultLengthUnits")
    return safe.prune(env)


def _collect_samples(app):
    """Find one live instance of each class we care about. Never raises."""
    samples = {name: None for name in EXPECTED}
    notes = []

    samples["Application"] = app
    samples["UserInterface"] = safe.get(app, "userInterface")
    samples["Document"] = safe.get(app, "activeDocument")
    samples["Viewport"] = safe.get(app, "activeViewport")

    selections = safe.get(samples["UserInterface"], "activeSelections")
    if safe.count_of(selections):
        samples["Selection"] = safe.call(selections, "item", 0, default=None)
    else:
        notes.append("Nothing selected in Fusion, so Selection could not be probed.")

    design, note = resolve_design(app, None)
    if design is None:
        notes.append("No design open: " + str(note))
        return samples, notes
    samples["Design"] = design
    samples["UnitsManager"] = safe.get(design, "unitsManager")

    root = safe.get(design, "rootComponent")
    samples["Component"] = root

    samples["Occurrence"] = _first(safe.get(root, "allOccurrences"))
    if samples["Occurrence"] is None:
        notes.append("Design has no occurrences (single-component design?).")

    joint = _first(safe.get(root, "allJoints"))
    samples["Joint"] = joint
    if joint is None:
        notes.append("Design has no joints.")
    else:
        samples["GeometricRelationship"] = _first(safe.get(joint, "geometricRelationships"))

    samples["AsBuiltJoint"] = _first(safe.get(root, "allAsBuiltJoints"))
    samples["JointOrigin"] = _first(safe.get(root, "allJointOrigins"))
    samples["RigidGroup"] = _first(safe.get(root, "allRigidGroups"))

    constraint = _first(safe.get(root, "allAssemblyConstraints"))
    samples["AssemblyConstraint"] = constraint
    if constraint is None:
        notes.append(
            "Design has no assembly constraints, so AssemblyConstraint and its "
            "GeometricRelationships could not be probed. This is the highest-value "
            "thing to test: add one Align constraint with a distance offset and re-run."
        )
    elif samples["GeometricRelationship"] is None:
        samples["GeometricRelationship"] = _first(
            safe.get(constraint, "geometricRelationships")
        )

    timeline = safe.get(design, "timeline")
    if safe.count_of(timeline):
        samples["TimelineObject"] = safe.call(timeline, "item", 0, default=None)
    else:
        notes.append("Timeline is empty (direct-modelling design, or a fresh document).")

    parameter = _first(safe.get(design, "userParameters")) or _first(
        safe.get(design, "allParameters")
    )
    samples["Parameter"] = parameter
    if parameter is None:
        notes.append("Design has no parameters.")

    return samples, notes


def _first(collection):
    for item in safe.iterate(collection, limit=1):
        return item
    return None


def _probe_attr(instance, name):
    try:
        value = getattr(instance, name)
    except AttributeError as exc:
        return {"ok": False, "exists": False, "error": safe.exception_summary(exc)}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "exists": True, "error": safe.exception_summary(exc)}
    return {
        "ok": True,
        "exists": True,
        "type": type(value).__name__,
        "object_type": safe.object_type(value) if hasattr(value, "objectType") else None,
        "is_none": value is None,
        "sample": _sample(value),
    }


def _sample(value):
    if value is None:
        return None
    if isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return safe.truncate(value, 160)
    if isinstance(value, (list, tuple)):
        return "<{0} of {1}>".format(type(value).__name__, len(value))
    count = safe.get(value, "count")
    if isinstance(count, int):
        return "<collection count={0}>".format(count)
    name = safe.get(value, "name")
    if isinstance(name, str):
        return "<{0} name={1!r}>".format(safe.short_type(value) or type(value).__name__, name[:80])
    return "<{0}>".format(safe.short_type(value) or type(value).__name__)


def _summarise(classes):
    probed = missing = failing = 0
    problems = []
    for class_name, block in classes.items():
        if block.get("status") != "probed":
            continue
        for attr, result in (block.get("attributes") or {}).items():
            probed += 1
            if not result.get("exists"):
                missing += 1
                problems.append("{0}.{1} does not exist".format(class_name, attr))
            elif not result.get("ok"):
                failing += 1
                problems.append(
                    "{0}.{1} raised: {2}".format(class_name, attr, result.get("error"))
                )
    return {
        "attributes_probed": probed,
        "missing": missing,
        "raising": failing,
        "problems": problems,
    }


def _verdict(report):
    summary = report.get("summary") or {}
    unprobed = [
        name for name, block in (report.get("classes") or {}).items()
        if block.get("status") != "probed"
    ]
    lines = []
    if summary.get("missing") or summary.get("raising"):
        lines.append(
            "{0} attribute(s) missing and {1} raised on this build -- see summary.problems. "
            "The extractor degrades gracefully for each, but the affected fields will be "
            "absent from payloads.".format(summary.get("missing"), summary.get("raising"))
        )
    else:
        lines.append(
            "Every attribute the extractor reads is present and readable on this build."
        )
    if unprobed:
        lines.append(
            "Not probed for lack of a live sample: " + ", ".join(sorted(unprobed))
            + ". Open a design containing those entities and re-run to cover them."
        )
    return " ".join(lines)
