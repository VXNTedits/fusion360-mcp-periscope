"""Targeted evaluated geometry context from Fusion.

This module deliberately does not walk topology.  It asks Fusion for the root
component's evaluated B-Rep bounds and, when the caller supplies entity tokens,
returns only the small set of direct properties Sprint 2 supports.

Standard library only and read-only: no API object is retained after the call,
and no Fusion setter or mutating method is used.
"""

from . import refs
from . import safe


MAX_ENTITY_TOKENS = 32
PRECISIONS = ("fast", "precise")
SUPPORTED_ENTITY_TYPES = (
    "Occurrence",
    "Component",
    "BRepBody",
    "ConstructionPlane",
)


class GeometryContextError(ValueError):
    """Predictable extractor error that the bridge can map to its envelope."""

    def __init__(self, code, message, detail=None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.detail = detail

    def as_dict(self):
        return safe.prune({
            "code": self.code,
            "message": self.message,
            "detail": self.detail,
        })


def extract_geometry_context(design, entity_tokens=None, precision="precise"):
    """Return evaluated root bounds and bounded context for tokened entities.

    ``precision`` is strict: a precise request only reads ``preciseBoundingBox``
    and never falls back to ``boundingBox``.  Invalid request shape is rejected
    before any Fusion property is read.  Resolution failures for individual
    tokens are inline so one stale token does not discard valid root bounds or
    the other requested entities.
    """
    precision = _validated_precision(precision)
    tokens = _validated_tokens(entity_tokens)

    collector = safe.Collector()
    units = safe.get(design, "unitsManager", collector=collector, where="Design")
    root = safe.get(design, "rootComponent", collector=collector, where="Design")
    timeline = safe.get(design, "timeline", collector=collector, where="Design")
    parent_document = safe.get(design, "parentDocument")

    root_bounds = _bounds(
        root,
        precision,
        units,
        "Component",
        "root",
        collector,
    ) if root is not None else _unavailable_bounds(
        precision,
        "Component",
        "root",
        "Design has no root component.",
    )

    entities = []
    resolved_count = 0
    incomplete_count = 0
    for token in tokens:
        try:
            entity = _resolve_unique_entity(design, token)
            if safe.get(entity, "isValid", None) is False:
                raise GeometryContextError(
                    "not_found",
                    "The token resolved to an entity Fusion reports as invalid or stale.",
                    {"token": token},
                )
            entity_type = safe.short_type(entity)
            if entity_type not in SUPPORTED_ENTITY_TYPES:
                raise GeometryContextError(
                    "unsupported",
                    "Entity token resolves to unsupported type '{0}'.".format(
                        entity_type or "unknown"
                    ),
                    {"token": token, "supported_types": list(SUPPORTED_ENTITY_TYPES)},
                )
            context = _entity_context(entity, entity_type, precision, units, collector)
            # Preserve the caller's saved token even when Fusion now returns a
            # different token string for the same entity.  The current token is
            # still available inside the normal entity reference.
            context["input_token"] = token
            entities.append(context)
            resolved_count += 1
            if not _entity_context_complete(context):
                incomplete_count += 1
        except GeometryContextError as exc:
            entities.append({"input_token": token, "error": exc.as_dict()})

    root_ok = not bool(root_bounds.get("error"))
    failed_count = len(tokens) - resolved_count
    payload = {
        "classification": "fusion_reported",
        "precision": precision,
        "document": safe.get_str(parent_document, "name"),
        "default_length_unit": safe.get_str(units, "defaultLengthUnits"),
        "timeline_marker": safe.get_num(timeline, "markerPosition", None, collector),
        "root_component": refs.entity_ref(root, collector) if root is not None else None,
        "root_bounds": root_bounds,
        "entities": entities,
        "coverage": {
            "complete": root_ok and failed_count == 0 and incomplete_count == 0,
            "root_bounds": "available" if root_ok else "unavailable",
            "requested_entities": len(tokens),
            "resolved_entities": resolved_count,
            "failed_entities": failed_count,
            "incomplete_entities": incomplete_count,
        },
        "notes": [
            (
                "Precise bounds include evaluated B-Rep bodies only; Fusion documents that "
                "all other geometry types are ignored."
                if precision == "precise"
                else (
                    "Fast bounds use Fusion's ordinary bounding-box property, whose "
                    "entity inclusion is not narrowed by this request."
                )
            ),
            "Precise mode never falls back to fast bounds.",
        ],
    }
    if collector.warnings:
        payload["warnings"] = collector.as_list()
    return safe.prune(payload)


def _validated_precision(precision):
    value = precision if isinstance(precision, str) else None
    if value not in PRECISIONS:
        raise GeometryContextError(
            "bad_request",
            "Parameter 'precision' must be exactly 'fast' or 'precise'.",
            {"received": precision, "supported": list(PRECISIONS)},
        )
    return value


def _validated_tokens(entity_tokens):
    if entity_tokens is None:
        tokens = []
    elif isinstance(entity_tokens, str):
        tokens = [entity_tokens]
    else:
        try:
            tokens = list(entity_tokens)
        except (TypeError, ValueError):
            raise GeometryContextError(
                "bad_request", "Parameter 'entity_tokens' must be a list of token strings."
            )
    if len(tokens) > MAX_ENTITY_TOKENS:
        raise GeometryContextError(
            "bad_request",
            "At most {0} entity tokens can be requested at once.".format(MAX_ENTITY_TOKENS),
            {"received": len(tokens), "maximum": MAX_ENTITY_TOKENS},
        )
    for index, token in enumerate(tokens):
        if not isinstance(token, str) or not token.strip():
            raise GeometryContextError(
                "bad_request",
                "Entity token at index {0} must be a non-empty string.".format(index),
                {"index": index},
            )
    return tokens


def _resolve_unique_entity(design, token):
    try:
        finder = getattr(design, "findEntityByToken")
        matches = finder(token)
    except Exception as exc:  # noqa: BLE001 - Fusion boundary
        raise GeometryContextError(
            "not_found",
            "Fusion could not resolve the requested entity token.",
            {"token": token, "reason": safe.exception_summary(exc)},
        )

    candidates = list(safe.iterate(matches, where="Design.findEntityByToken", limit=64))
    if not candidates:
        raise GeometryContextError(
            "not_found", "No entity matches the requested token.", {"token": token}
        )
    if len(candidates) > 1:
        raise GeometryContextError(
            "ambiguous_token",
            "The token resolves to more than one entity; PERISCOPE will not choose one.",
            {
                "token": token,
                "candidate_count": len(candidates),
                "candidates": [
                    safe.prune({
                        "type": safe.short_type(candidate),
                        "name": safe.get_str(candidate, "name"),
                        "path": safe.get_str(candidate, "fullPathName"),
                    })
                    for candidate in candidates[:12]
                ],
            },
        )
    return candidates[0]


def _entity_context(entity, entity_type, precision, units, collector):
    if entity_type == "Occurrence":
        return _occurrence_context(entity, precision, units, collector)
    if entity_type == "Component":
        return _component_context(entity, precision, units, collector)
    if entity_type == "BRepBody":
        return _body_context(entity, precision, units, collector)
    if entity_type == "ConstructionPlane":
        return _plane_context(entity, units, collector)
    raise GeometryContextError(
        "unsupported", "Unsupported entity type '{0}'.".format(entity_type or "unknown")
    )


def _entity_context_complete(context):
    """Whether the direct fields promised for this supported type were readable."""
    entity_type = context.get("entity_type")
    if entity_type == "Occurrence":
        transform = context.get("transform", {})
        return (
            not context.get("bounds", {}).get("error")
            and not transform.get("error")
            and all(
                transform.get(field) is not None
                for field in ("matrix", "origin", "x_axis", "y_axis", "z_axis")
            )
        )
    if entity_type in ("Component", "BRepBody"):
        return not context.get("bounds", {}).get("error")
    if entity_type == "ConstructionPlane":
        geometry = context.get("geometry", {})
        if (
            geometry.get("error")
            or geometry.get("origin") is None
            or geometry.get("normal") is None
            or context.get("definition_supported") is not True
        ):
            return False

        definition = context.get("definition", {})
        if context.get("definition_type") == "ConstructionPlaneOffsetDefinition":
            return (
                definition.get("planar_entity") is not None
                and definition.get("offset") is not None
            )
        if context.get("definition_type") == "OriginConstructionPlane":
            return definition.get("kind") is not None
        return False
    return False


def _occurrence_context(occurrence, precision, units, collector):
    matrix = safe.get(
        occurrence, "transform2", collector=collector, where="Occurrence"
    )
    return safe.prune({
        "input_token": safe.get_str(occurrence, "entityToken", collector=collector),
        "entity": refs.occurrence_ref(occurrence, collector),
        "entity_type": "Occurrence",
        "classification": "fusion_reported",
        "assembly_context": refs.occurrence_ref(
            safe.get(occurrence, "assemblyContext"), collector
        ),
        "is_grounded": safe.get_bool(occurrence, "isGrounded", None, collector),
        "is_ground_to_parent": safe.get_bool(
            occurrence, "isGroundToParent", None, collector
        ),
        "transform": _matrix(matrix, "Occurrence.transform2", units, collector),
        "bounds": _bounds(
            occurrence,
            precision,
            units,
            "Occurrence",
            "assembly_context",
            collector,
        ),
    })


def _component_context(component, precision, units, collector):
    return safe.prune({
        "input_token": safe.get_str(component, "entityToken", collector=collector),
        "entity": refs.entity_ref(component, collector),
        "entity_type": "Component",
        "classification": "fusion_reported",
        "revision_id": safe.get_str(component, "revisionId", collector=collector),
        "bounds": _bounds(
            component,
            precision,
            units,
            "Component",
            "component_world",
            collector,
        ),
    })


def _body_context(body, precision, units, collector):
    assembly_context = safe.get(body, "assemblyContext")
    coordinate_system = "assembly_context" if assembly_context is not None else "component_world"
    return safe.prune({
        "input_token": safe.get_str(body, "entityToken", collector=collector),
        "entity": refs.entity_ref(body, collector),
        "entity_type": "BRepBody",
        "classification": "fusion_reported",
        "owning_component": refs.entity_ref(
            safe.get(body, "parentComponent", collector=collector, where="BRepBody"), collector
        ),
        "assembly_context": refs.occurrence_ref(assembly_context, collector),
        "revision_id": safe.get_str(body, "revisionId", collector=collector),
        "bounds": _bounds(
            body,
            precision,
            units,
            "BRepBody",
            coordinate_system,
            collector,
        ),
    })


def _plane_context(plane, units, collector):
    component = safe.get(
        plane, "component", collector=collector, where="ConstructionPlane"
    )
    geometry = safe.get(
        plane, "geometry", collector=collector, where="ConstructionPlane"
    )
    transform = safe.get(
        plane, "transform", collector=collector, where="ConstructionPlane"
    )
    definition = safe.get(
        plane, "definition", collector=collector, where="ConstructionPlane"
    )
    is_deletable = safe.get_bool(plane, "isDeletable", None, collector)
    assembly_context = safe.get(plane, "assemblyContext")

    definition_block = _plane_definition(
        definition, _origin_plane_kind(plane, component), units, collector
    )
    return safe.prune({
        "input_token": safe.get_str(plane, "entityToken", collector=collector),
        "entity": refs.entity_ref(plane, collector),
        "entity_type": "ConstructionPlane",
        "classification": "fusion_reported",
        "component": refs.entity_ref(
            component, collector,
        ),
        "assembly_context": refs.occurrence_ref(assembly_context, collector),
        "is_deletable": is_deletable,
        "is_parametric": safe.get_bool(plane, "isParametric", None, collector),
        "geometry": _plane_geometry(
            geometry,
            units,
            collector,
            "assembly_context" if assembly_context is not None else "native_component_context",
        ),
        "transform": _matrix(
            transform, "ConstructionPlane.transform", units, collector
        ) if transform is not None else None,
        "definition_type": definition_block.get("definition_type"),
        "definition_supported": definition_block.get("definition_supported"),
        "definition": definition_block.get("definition"),
    })


def _plane_definition(definition, origin_plane_kind, units, collector):
    if definition is None:
        if origin_plane_kind is not None:
            return {
                "definition_type": "OriginConstructionPlane",
                "definition_supported": True,
                "definition": {
                    "kind": origin_plane_kind,
                    "source": "Component.{0}".format(origin_plane_kind),
                    "orientation_source": "ConstructionPlane.geometry",
                },
            }
        return {
            "definition_type": "unavailable",
            "definition_supported": False,
            "definition": {
                "reason": "Fusion did not return a construction-plane definition.",
                "orientation_source": "ConstructionPlane.geometry",
            },
        }

    definition_type = safe.short_type(definition)
    if definition_type != "ConstructionPlaneOffsetDefinition":
        return {
            "definition_type": definition_type,
            "definition_supported": False,
            "definition": {
                "reason": "This construction-plane definition subtype is outside Sprint 2 scope.",
                "orientation_source": "ConstructionPlane.geometry",
            },
        }

    offset_parameter = safe.get(
        definition,
        "offset",
        collector=collector,
        where="ConstructionPlaneOffsetDefinition",
    )
    offset = refs.parameter_value(offset_parameter, units, collector)
    if offset is not None:
        token = safe.get_str(offset_parameter, "entityToken", collector=collector)
        if token:
            offset["token"] = token
    planar_entity = safe.get(
        definition,
        "planarEntity",
        collector=collector,
        where="ConstructionPlaneOffsetDefinition",
    )
    return {
        "definition_type": definition_type,
        "definition_supported": True,
        "definition": safe.prune({
            "planar_entity": refs.entity_ref(planar_entity, collector),
            "offset": offset,
            "orientation_source": "ConstructionPlane.geometry",
        }),
    }


def _origin_plane_kind(plane, component):
    """Identify an origin plane by direct component properties, not by its name."""
    if plane is None or component is None:
        return None
    target = safe.get(plane, "nativeObject") or plane
    for property_name in (
        "xYConstructionPlane",
        "xZConstructionPlane",
        "yZConstructionPlane",
    ):
        candidate = safe.get(component, property_name)
        if candidate is None:
            continue
        candidate_native = safe.get(candidate, "nativeObject") or candidate
        try:
            if candidate_native is target or candidate_native == target:
                return property_name
        except Exception:  # noqa: BLE001 - proxy comparison can fail
            continue
    return None


def _plane_geometry(geometry, units, collector, coordinate_system):
    if geometry is None:
        return {
            "error": {
                "code": "unavailable",
                "message": "Fusion did not return ConstructionPlane.geometry.",
            }
        }
    return safe.prune({
        "source": "ConstructionPlane.geometry",
        "coordinate_system": coordinate_system,
        "origin": _point(safe.get(geometry, "origin", collector=collector), units, collector),
        "normal": _vector(safe.get(geometry, "normal", collector=collector), collector),
        "u_direction": _vector(
            safe.get(geometry, "uDirection", collector=collector), collector
        ),
        "v_direction": _vector(
            safe.get(geometry, "vDirection", collector=collector), collector
        ),
    })


def _bounds(entity, precision, units, owner_type, coordinate_system, collector):
    property_name = "preciseBoundingBox" if precision == "precise" else "boundingBox"
    source = "{0}.{1}".format(owner_type, property_name)
    box = safe.get(entity, property_name, collector=collector, where=owner_type)
    if box is None:
        return _unavailable_bounds(
            precision,
            owner_type,
            coordinate_system,
            "Fusion did not return {0}; no fallback was attempted.".format(source),
        )

    minimum = safe.get(box, "minPoint", collector=collector, where="BoundingBox3D")
    maximum = safe.get(box, "maxPoint", collector=collector, where="BoundingBox3D")
    min_coords = refs.point3d(minimum, collector)
    max_coords = refs.point3d(maximum, collector)
    if min_coords is None or max_coords is None or len(min_coords) != 3 or len(max_coords) != 3:
        return _unavailable_bounds(
            precision,
            owner_type,
            coordinate_system,
            "Fusion returned an unreadable {0}.".format(source),
        )
    if any(value is None for value in min_coords + max_coords):
        return _unavailable_bounds(
            precision,
            owner_type,
            coordinate_system,
            "Fusion returned incomplete coordinates for {0}.".format(source),
        )

    extents = [max_coords[index] - min_coords[index] for index in range(3)]
    return {
        "source": source,
        "classification": "fusion_reported",
        "precision": precision,
        "coordinate_system": coordinate_system,
        "inclusion": _bounds_inclusion(precision),
        "minimum": _point(minimum, units, collector),
        "maximum": _point(maximum, units, collector),
        "extents": dict({
            "classification": "derived_from_fusion_geometry",
            "formula": "maximum - minimum per coordinate axis",
        }, **{
            axis: _length(extents[index], units)
            for index, axis in enumerate(("x", "y", "z"))
        }),
    }


def _unavailable_bounds(precision, owner_type, coordinate_system, message):
    property_name = "preciseBoundingBox" if precision == "precise" else "boundingBox"
    return {
        "source": "{0}.{1}".format(owner_type, property_name),
        "classification": "fusion_reported",
        "precision": precision,
        "coordinate_system": coordinate_system,
        "inclusion": _bounds_inclusion(precision),
        "error": {"code": "unavailable", "message": message},
    }


def _matrix(matrix, source, units, collector):
    if matrix is None:
        return {
            "source": source,
            "error": {"code": "unavailable", "message": "Fusion did not return {0}.".format(source)},
        }

    values = safe.call(
        matrix, "asArray", default=None, collector=collector, where="Matrix3D"
    )
    try:
        values = [float(value) for value in values] if values is not None else None
    except (TypeError, ValueError):
        values = None
    if values is not None and len(values) != 16:
        collector.warn(
            "Matrix3D.asArray",
            message="expected 16 matrix values, received {0}".format(len(values)),
        )
        values = None

    coordinate_system = safe.call(
        matrix,
        "getAsCoordinateSystem",
        default=None,
        collector=collector,
        where="Matrix3D",
    )
    origin = x_axis = y_axis = z_axis = None
    try:
        origin, x_axis, y_axis, z_axis = coordinate_system
    except (TypeError, ValueError):
        if coordinate_system is not None:
            collector.warn(
                "Matrix3D.getAsCoordinateSystem",
                message="Fusion returned an unexpected coordinate-system result.",
            )

    block = safe.prune({
        "source": source,
        "matrix": values,
        "origin": _point(origin, units, collector),
        "x_axis": _vector(x_axis, collector),
        "y_axis": _vector(y_axis, collector),
        "z_axis": _vector(z_axis, collector),
    })
    if values is None and origin is None:
        block["error"] = {
            "code": "unavailable",
            "message": "Fusion did not return readable matrix data for {0}.".format(source),
        }
    return block


def _bounds_inclusion(precision):
    if precision == "precise":
        return "evaluated B-Rep bodies only; all other geometry types are ignored"
    return "Fusion ordinary bounding box; entity inclusion is not narrowed by this property"


def _point(point, units, collector):
    coords = refs.point3d(point, collector)
    if coords is None or any(value is None for value in coords):
        return None
    return {
        "value": {axis: coords[index] for index, axis in enumerate(("x", "y", "z"))},
        "internal_unit": refs.INTERNAL_LENGTH_UNIT,
        "display": {
            axis: refs.format_value(
                units,
                coords[index],
                safe.get_str(units, "defaultLengthUnits") or "DefaultDistance",
            )
            for index, axis in enumerate(("x", "y", "z"))
        },
    }


def _vector(vector, collector):
    coords = refs.vector3d(vector, collector)
    if coords is None or any(value is None for value in coords):
        return None
    return {axis: coords[index] for index, axis in enumerate(("x", "y", "z"))}


def _length(value, units):
    default_unit = safe.get_str(units, "defaultLengthUnits") or "DefaultDistance"
    return safe.prune({
        "value": value,
        "internal_unit": refs.INTERNAL_LENGTH_UNIT,
        "display": refs.format_value(units, value, default_unit),
    })
