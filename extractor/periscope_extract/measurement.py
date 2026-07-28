"""Direct, token-addressed measurements from Fusion.

This module deliberately does not discover geometry or infer design intent.  It
resolves the tokens a caller already has, verifies that Fusion documents those
entity types for the requested operation, and either calls ``MeasureManager``
or reads the unique centre of a circular B-Rep edge.

Standard library only; every operation is read-only.
"""

import math

from . import refs
from . import safe


class MeasurementError(Exception):
    """A small extractor-side error that bridge code can map without coupling."""

    def __init__(self, code, message, detail=None):
        self.code = code
        self.message = message
        self.detail = detail
        super().__init__(message)


_KINDS = ("minimum_distance", "angle", "center_distance")

# Autodesk documents these persistent entity types for
# MeasureManager.measureMinimumDistance.  Transient Plane geometry is omitted
# because it cannot be supplied through Design.findEntityByToken.
_MINIMUM_DISTANCE_TYPES = {
    "Occurrence",
    "BRepBody",
    "BRepFace",
    "BRepEdge",
    "BRepVertex",
    "ConstructionPlane",
    "ConstructionAxis",
    "ConstructionPoint",
    # Concrete SketchEntity subtypes.  Keeping this explicit avoids accepting
    # non-measurable Sketch objects such as dimensions and profiles merely
    # because their type name starts with "Sketch".
    "SketchPoint",
    "SketchLine",
    "SketchArc",
    "SketchCircle",
    "SketchConicCurve",
    "SketchEllipse",
    "SketchEllipticalArc",
    "SketchFittedSpline",
    "SketchFixedSpline",
    "SketchControlPointSpline",
    "SketchText",
}

_ANGLE_POINT_TYPES = {"ConstructionPoint", "BRepVertex", "SketchPoint"}
_ANGLE_LINEAR_TYPES = {"ConstructionAxis", "SketchLine"}
_ANGLE_PLANAR_TYPES = {"ConstructionPlane"}
_CIRCULAR_GEOMETRY_TYPES = {"Circle3D", "Arc3D"}


def measure(
    app,
    design,
    kind,
    entity_token_one,
    entity_token_two,
    entity_token_three=None,
    document_name=None,
):
    """Measure two token-addressed entities, or three points for an angle.

    ``minimum_distance`` and ``angle`` are direct MeasureManager reads.
    ``center_distance`` is explicitly labelled derived arithmetic over two
    Fusion-provided circular-edge centres.

    Raises :class:`MeasurementError` for all expected request/capability
    failures.  This keeps Fusion knowledge here while letting the bridge map
    stable error codes without importing bridge infrastructure.
    """
    if kind not in _KINDS:
        raise MeasurementError(
            "bad_request",
            "Unsupported measurement kind {0!r}; expected one of {1}.".format(
                kind, ", ".join(_KINDS)
            ),
        )
    if design is None:
        raise MeasurementError("not_found", "No Fusion Design was supplied for measurement.")
    if entity_token_three is not None and kind != "angle":
        raise MeasurementError(
            "bad_request",
            "entity_token_three is only valid for kind='angle'.",
        )

    collector = safe.Collector()
    resolved = [
        _resolve_token(design, entity_token_one, "one", document_name, collector),
        _resolve_token(design, entity_token_two, "two", document_name, collector),
    ]
    if entity_token_three is not None:
        resolved.append(
            _resolve_token(design, entity_token_three, "three", document_name, collector)
        )

    entities = [item["entity"] for item in resolved]
    if kind == "minimum_distance":
        _validate_minimum_distance(entities)
        result = _measure_manager_call(app, "measureMinimumDistance", entities)
        payload = _result_payload(
            design,
            document_name,
            kind,
            "MeasureManager.measureMinimumDistance",
            "fusion_measured",
            resolved,
            result,
            refs.INTERNAL_LENGTH_UNIT,
            collector,
        )
    elif kind == "angle":
        _validate_angle(entities)
        result = _measure_manager_call(app, "measureAngle", entities)
        payload = _result_payload(
            design,
            document_name,
            kind,
            "MeasureManager.measureAngle",
            "fusion_measured",
            resolved,
            result,
            refs.INTERNAL_ANGLE_UNIT,
            collector,
        )
    else:
        _validate_center_distance(entities)
        payload = _center_distance_payload(
            design, document_name, resolved, collector
        )

    if collector.warnings:
        payload["warnings"] = collector.as_list()
    else:
        payload["warnings"] = []
    return payload


def _resolve_token(design, token, position, document_name, collector):
    if not isinstance(token, str) or not token.strip():
        raise MeasurementError(
            "bad_request",
            "entity_token_{0} must be a non-empty string.".format(position),
        )

    try:
        matches = design.findEntityByToken(token)
    except Exception as exc:  # noqa: BLE001 - Fusion proxy boundary
        raise MeasurementError(
            "not_found",
            "Fusion could not resolve entity_token_{0} in document {1!r}.".format(
                position, _document_name(design) or document_name or "active design"
            ),
            detail=safe.exception_summary(exc),
        )

    # Current Fusion returns a BaseVector here: it is iterable but deliberately
    # has no collection-style ``count`` property. That absence is expected, so
    # do not turn the generic iterator fallback into a user-visible warning.
    candidates = list(
        safe.iterate(matches, where="Design.findEntityByToken({0})".format(position))
    )
    if not candidates:
        raise MeasurementError(
            "not_found",
            "entity_token_{0} did not match an entity in document {1!r}.".format(
                position, _document_name(design) or document_name or "active design"
            ),
            detail={"token_position": position, "input_token": token},
        )
    if len(candidates) != 1:
        raise MeasurementError(
            "ambiguous_token",
            "entity_token_{0} matched {1} entities; PERISCOPE will not choose one.".format(
                position, len(candidates)
            ),
            detail={
                "token_position": position,
                "input_token": token,
                "candidate_count": len(candidates),
                "candidates": [
                    safe.prune({
                        "type": safe.short_type(candidate),
                        "name": safe.get_str(candidate, "name"),
                    })
                    for candidate in candidates[:8]
                ],
            },
        )

    entity = candidates[0]
    if safe.get(entity, "isValid", True) is False:
        raise MeasurementError(
            "not_found",
            "entity_token_{0} resolved to an invalid Fusion entity.".format(position),
            detail={"token_position": position, "input_token": token},
        )
    reference = refs.entity_ref(entity, collector) or {}
    reference["input_token"] = token
    return {"position": position, "reference": safe.prune(reference), "entity": entity}


def _validate_minimum_distance(entities):
    for index, entity in enumerate(entities):
        entity_type = safe.short_type(entity)
        if entity_type not in _MINIMUM_DISTANCE_TYPES:
            _unsupported_entity("minimum_distance", index, entity_type)


def _validate_angle(entities):
    if len(entities) == 3:
        for index, entity in enumerate(entities):
            entity_type = safe.short_type(entity)
            if entity_type not in _ANGLE_POINT_TYPES:
                raise MeasurementError(
                    "unsupported",
                    "Three-point angles require three ConstructionPoint, BRepVertex, "
                    "or SketchPoint entities; input {0} is {1}.".format(
                        _position_name(index), entity_type or "unknown"
                    ),
                )
        return

    for index, entity in enumerate(entities):
        entity_type = safe.short_type(entity)
        if entity_type in _ANGLE_POINT_TYPES | _ANGLE_LINEAR_TYPES | _ANGLE_PLANAR_TYPES:
            continue
        if entity_type == "BRepEdge" and _geometry_type(entity) == "Line3D":
            continue
        if entity_type == "BRepFace" and _geometry_type(entity) == "Plane":
            continue
        _unsupported_entity("angle", index, entity_type, _geometry_type(entity))


def _validate_center_distance(entities):
    for index, entity in enumerate(entities):
        entity_type = safe.short_type(entity)
        geometry_type = _geometry_type(entity)
        if entity_type != "BRepEdge" or geometry_type not in _CIRCULAR_GEOMETRY_TYPES:
            raise MeasurementError(
                "unsupported",
                "center_distance input {0} must be a circular or arc BRepEdge; got "
                "{1}{2}.".format(
                    _position_name(index),
                    entity_type or "unknown",
                    " with " + geometry_type if geometry_type else "",
                ),
            )


def _unsupported_entity(kind, index, entity_type, geometry_type=None):
    suffix = " with {0} geometry".format(geometry_type) if geometry_type else ""
    raise MeasurementError(
        "unsupported",
        "Measurement kind {0!r} does not support input {1} of type {2}{3}.".format(
            kind, _position_name(index), entity_type or "unknown", suffix
        ),
    )


def _measure_manager_call(app, method_name, entities):
    manager = safe.get(app, "measureManager")
    if manager is None:
        raise MeasurementError(
            "unsupported", "This Fusion build did not provide Application.measureManager."
        )
    try:
        method = getattr(manager, method_name)
        result = method(*entities)
    except Exception as exc:  # noqa: BLE001 - Fusion proxy boundary
        raise MeasurementError(
            "unsupported",
            "Fusion could not complete {0} for the supplied entities.".format(method_name),
            detail=safe.exception_summary(exc),
        )
    if result is None:
        raise MeasurementError(
            "unsupported",
            "Fusion returned no MeasureResults from {0}.".format(method_name),
        )
    return result


def _result_payload(
    design,
    document_name,
    kind,
    method,
    classification,
    resolved,
    result,
    internal_unit,
    collector,
):
    value = _required_number(result, "value", method)
    units = safe.get(design, "unitsManager", collector=collector)
    payload = _base_payload(
        design, document_name, kind, method, classification, resolved, collector
    )
    payload.update({
        "value": value,
        "internal_unit": internal_unit,
        "display_unit": (
            "deg"
            if internal_unit == refs.INTERNAL_ANGLE_UNIT
            else safe.get_str(units, "defaultLengthUnits")
        ),
        "display": refs.format_value(
            units, value, None, angle=(internal_unit == refs.INTERNAL_ANGLE_UNIT)
        ),
    })
    if internal_unit == refs.INTERNAL_ANGLE_UNIT:
        payload["degrees"] = math.degrees(value)
        payload["degrees_display"] = refs.format_value(units, value, "deg", angle=True)

    position_names = (
        ("positionOne", "positionTwo", "positionThree")
        if internal_unit == refs.INTERNAL_ANGLE_UNIT
        else ("positionOne", "positionTwo")
    )
    for index, name in enumerate(position_names):
        point = _optional_property(result, name, collector)
        shaped = _point_payload(point, units)
        if shaped is not None:
            payload["position_{0}".format(_position_name(index))] = shaped
    return safe.prune(payload)


def _center_distance_payload(design, document_name, resolved, collector):
    units = safe.get(design, "unitsManager", collector=collector)
    coordinate_contexts = [
        _center_coordinate_context(item["entity"], collector) for item in resolved
    ]
    _require_common_center_context(coordinate_contexts)
    centers = []
    for index, item in enumerate(resolved):
        geometry = safe.get(item["entity"], "geometry")
        center = safe.get(geometry, "center")
        coords = _coordinates(center)
        if coords is None:
            raise MeasurementError(
                "unsupported",
                "Fusion did not provide a unique centre for circular edge input {0}.".format(
                    _position_name(index)
                ),
            )
        centers.append((center, coords))

    one = centers[0][1]
    two = centers[1][1]
    value = math.sqrt(sum((two[index] - one[index]) ** 2 for index in range(3)))
    payload = _base_payload(
        design,
        document_name,
        "center_distance",
        "geometry_centres",
        "derived_from_fusion_geometry",
        resolved,
        collector,
    )
    position_one = _point_payload(centers[0][0], units)
    position_two = _point_payload(centers[1][0], units)
    position_one["coordinate_context"] = coordinate_contexts[0]["reference"]
    position_two["coordinate_context"] = coordinate_contexts[1]["reference"]
    payload.update({
        "value": value,
        "internal_unit": refs.INTERNAL_LENGTH_UNIT,
        "display_unit": safe.get_str(units, "defaultLengthUnits"),
        "display": refs.format_value(units, value),
        "position_one": position_one,
        "position_two": position_two,
        "calculation": {
            "formula": "sqrt((x2-x1)^2 + (y2-y1)^2 + (z2-z1)^2)",
            "inputs": "Fusion-provided Circle3D/Arc3D centre coordinates in centimetres",
            "assumptions": (
                "Both centres use the compatible coordinate context recorded for each "
                "input. Assembly-context proxy geometry is treated as sharing the active "
                "design assembly frame; native geometry is accepted only when both edges "
                "belong to the same component."
            ),
        },
    })
    return safe.prune(payload)


def _center_coordinate_context(entity, collector):
    """Describe the direct Fusion context in which an edge centre is reported."""
    occurrence = safe.get(entity, "assemblyContext")
    if occurrence is not None:
        return {
            "kind": "assembly_context",
            "identity": occurrence,
            "reference": safe.prune({
                "kind": "assembly_context",
                "occurrence": refs.occurrence_ref(occurrence, collector),
            }),
        }

    body = safe.get(entity, "body")
    component = safe.get(body, "parentComponent")
    if component is not None:
        return {
            "kind": "native_component_context",
            "identity": component,
            "reference": safe.prune({
                "kind": "native_component_context",
                "component": refs.entity_ref(component, collector),
            }),
        }

    raise MeasurementError(
        "unsupported",
        "Fusion did not expose the BRepEdge assembly context or owning component, so "
        "PERISCOPE cannot establish a common coordinate frame for center_distance.",
    )


def _require_common_center_context(contexts):
    kinds = [context["kind"] for context in contexts]
    if kinds[0] != kinds[1]:
        raise MeasurementError(
            "unsupported",
            "center_distance will not mix assembly-context and native-component edge "
            "coordinates.",
        )
    if kinds[0] == "assembly_context":
        return
    first = contexts[0]["identity"]
    second = contexts[1]["identity"]
    try:
        same_component = first is second or first == second
    except Exception:  # noqa: BLE001 - Fusion proxy comparison can fail
        same_component = False
    if not same_component:
        raise MeasurementError(
            "unsupported",
            "Native BRepEdge centres belong to different component coordinate frames; "
            "select assembly-context proxy edges instead.",
        )


def _base_payload(
    design, document_name, kind, method, classification, resolved, collector
):
    timeline = safe.get(design, "timeline", collector=collector)
    units = safe.get(design, "unitsManager", collector=collector)
    resolved_document = _document_name(design)
    return safe.prune({
        "kind": kind,
        "method": method,
        "classification": classification,
        "inputs": [item["reference"] for item in resolved],
        "document": resolved_document or document_name,
        "requested_document": document_name,
        "default_length_units": safe.get_str(units, "defaultLengthUnits"),
        "timeline_marker_position": safe.get_num(timeline, "markerPosition"),
        "coverage": {
            "token_resolution": "Design.findEntityByToken (exactly one match required)",
            "source": method,
            "complete": True,
        },
    })


def _document_name(design):
    document = safe.get(design, "parentDocument")
    return safe.get_str(document, "name")


def _geometry_type(entity):
    return safe.short_type(safe.get(entity, "geometry"))


def _required_number(obj, attribute, source):
    try:
        value = float(getattr(obj, attribute))
    except (AttributeError, TypeError, ValueError) as exc:
        raise MeasurementError(
            "unsupported",
            "Fusion returned no numeric {0} from {1}.".format(attribute, source),
            detail=safe.exception_summary(exc),
        )
    if not math.isfinite(value):
        raise MeasurementError(
            "unsupported",
            "Fusion returned a non-finite {0} from {1}.".format(attribute, source),
        )
    return value


def _optional_property(obj, attribute, collector):
    try:
        return getattr(obj, attribute)
    except AttributeError:
        return None
    except Exception as exc:  # noqa: BLE001 - Fusion proxy boundary
        collector.warn("MeasureResults.{0}".format(attribute), exc)
        return None


def _point_payload(point, units):
    coords = _coordinates(point)
    if coords is None:
        return None
    displays = [refs.format_value(units, coordinate) for coordinate in coords]
    return safe.prune({
        "coordinates_cm": coords,
        "formatted_coordinates": displays if any(displays) else None,
    })


def _coordinates(point):
    if point is None:
        return None
    coordinates = []
    for axis in ("x", "y", "z"):
        try:
            value = float(getattr(point, axis))
        except (AttributeError, TypeError, ValueError):
            return None
        if not math.isfinite(value):
            return None
        coordinates.append(value)
    return coordinates


def _position_name(index):
    return ("one", "two", "three")[index]
