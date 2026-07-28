"""Parameter extraction: user parameters and model parameters.

User parameters come first and are reported in full -- they are the ones a
person named and typed an expression for. Model parameters (Fusion's
auto-generated d1, d2, ...) are included because a constraint's offset is one
of them, and tracing "which parameter drives this offset" is a real diagnostic
path. Large designs have thousands, so they are capped with an honest note.
"""

from time import monotonic

from . import refs
from . import safe

MAX_MODEL_PARAMS = 1500
DIMENSION_ATTACHMENT_BUDGET_SECONDS = 4.0

PARAMETER_NOTE = (
    "Parameters are feature inputs and design intent. They are not final evaluated "
    "dimensions after downstream split, remove, move, pattern, scale or other "
    "shape-changing features. Use get_geometry_context or measure for physical size "
    "and clearance."
)

_DIMENSION_ORIENTATIONS = {
    0: "aligned",
    1: "horizontal",
    2: "vertical",
}

_DIMENSION_ENTITY_FIELDS = {
    "SketchLinearDimension": (
        ("entity_one", "entityOne"),
        ("entity_two", "entityTwo"),
    ),
    "SketchAngularDimension": (
        ("line_one", "lineOne"),
        ("line_two", "lineTwo"),
    ),
    "SketchDiameterDimension": (("entity", "entity"),),
    "SketchRadialDimension": (("entity", "entity"),),
}


def extract_parameters(design):
    collector = safe.Collector()
    units = safe.get(design, "unitsManager", collector=collector)
    dimension_indexes = {}

    user_params = []
    for param in safe.iterate(
        safe.get(design, "userParameters", collector=collector), collector, "userParameters"
    ):
        try:
            user_params.append(_param(param, units, collector, is_user=True))
        except Exception as exc:  # noqa: BLE001
            user_params.append(safe.error_node("user_parameter", exc))

    user_names = {p.get("name") for p in user_params if isinstance(p, dict)}

    model_params = []
    truncated = False
    attachment_deadline = monotonic() + DIMENSION_ATTACHMENT_BUDGET_SECONDS
    attachment_budget_exhausted = False
    attachment_parameters_inspected = 0
    attachment_parameters_skipped = 0
    attachments_reported = 0
    all_params = safe.get(design, "allParameters", collector=collector)
    total = safe.count_of(all_params, collector)
    for param in safe.iterate(all_params, collector, "allParameters", limit=MAX_MODEL_PARAMS):
        try:
            name = safe.get_str(param, "name", collector=collector)
            if name in user_names:
                continue
            if not attachment_budget_exhausted and monotonic() >= attachment_deadline:
                attachment_budget_exhausted = True
            include_attachment = not attachment_budget_exhausted
            if include_attachment:
                attachment_parameters_inspected += 1
            else:
                attachment_parameters_skipped += 1
            shaped = _param(
                param,
                units,
                collector,
                is_user=False,
                dimension_indexes=dimension_indexes,
                include_dimension_attachment=include_attachment,
            )
            model_params.append(shaped)
            if shaped.get("dimension_attachment") is not None:
                attachments_reported += 1
        except Exception as exc:  # noqa: BLE001
            model_params.append(safe.error_node("model_parameter", exc))
    if total and total > MAX_MODEL_PARAMS:
        truncated = True

    payload = {
        "user_parameters": user_params,
        "model_parameters": model_params,
        "counts": {
            "user": len(user_params),
            "model_reported": len(model_params),
            "all_parameters": total,
        },
        "units": safe.prune({
            "internal": safe.get_str(units, "internalUnits", collector=collector),
            "default_length": safe.get_str(units, "defaultLengthUnits", collector=collector),
        }) or None,
        "note": PARAMETER_NOTE,
        "dimension_attachment_coverage": {
            "complete": not attachment_budget_exhausted,
            "budget_seconds": DIMENSION_ATTACHMENT_BUDGET_SECONDS,
            "parameters_inspected": attachment_parameters_inspected,
            "parameters_skipped": attachment_parameters_skipped,
            "attachments_reported": attachments_reported,
        },
    }
    if truncated:
        payload["truncated"] = (
            "Reported the first {0} of {1} parameters. User parameters are always "
            "complete.".format(MAX_MODEL_PARAMS, total)
        )
    if attachment_budget_exhausted:
        collector.warn(
            "dimension_attachment_coverage",
            message=(
                "Stopped optional sketch-dimension attachment inspection after the "
                "{0:.1f} second budget. Base parameter and provenance fields remain "
                "available; {1} reported model parameters were not inspected for "
                "attachments."
            ).format(
                DIMENSION_ATTACHMENT_BUDGET_SECONDS,
                attachment_parameters_skipped,
            ),
        )
    if collector.warnings:
        payload["warnings"] = collector.as_list()
    return payload


def _param(
    param,
    units,
    collector,
    is_user,
    dimension_indexes=None,
    include_dimension_attachment=True,
):
    value = safe.get_num(param, "value", None, collector)
    unit = safe.get_str(param, "unit", None, collector)
    node = {
        "name": safe.get_str(param, "name", collector=collector),
        "expression": safe.get_str(param, "expression", None, collector),
        "value": value,
        "unit": unit,
        "display": refs.format_value(units, value, unit),
        "comment": safe.get_str(param, "comment", None, collector) or None,
        "is_user_parameter": is_user,
        "token": safe.get_str(param, "entityToken", None, collector),
    }
    if is_user:
        node["is_favorite"] = safe.get_bool(param, "isFavorite")
    else:
        # Which feature created this parameter is the whole reason a model
        # parameter is worth reporting. Both are ModelParameter-only, so their
        # absence on some other Parameter subtype is expected, not a fault.
        node["role"] = safe.get_str(param, "role") or None
        created_by = safe.get(param, "createdBy")
        if created_by is not None:
            node["created_by"] = _created_by_ref(created_by, param)
            if include_dimension_attachment:
                attachment = _dimension_attachment_for_parameter(
                    param,
                    created_by,
                    dimension_indexes if dimension_indexes is not None else {},
                    collector,
                )
                if attachment is not None:
                    node["dimension_attachment"] = attachment
    return safe.prune(node)


def _created_by_ref(created_by, param):
    """Shape provenance without assuming every creator has a display name."""
    component = safe.get(param, "component")
    if component is None:
        component = safe.get(created_by, "parentComponent")
    if component is None:
        sketch = safe.get(created_by, "parentSketch")
        component = safe.get(sketch, "parentComponent")

    context = safe.get(created_by, "assemblyContext")
    return safe.prune({
        "type": safe.short_type(created_by),
        "name": safe.get_str(created_by, "name"),
        "token": safe.get_str(created_by, "entityToken"),
        "component": refs.entity_ref(component),
        "assembly_context": refs.occurrence_ref(context),
    }) or None


def _dimension_attachment_for_parameter(
    param, created_by, dimension_indexes, collector
):
    creator_type = safe.short_type(created_by)
    direct_dimension = _is_sketch_dimension_type(creator_type)
    if creator_type == "Sketch":
        sketch = created_by
        fallback = None
    elif direct_dimension:
        sketch = safe.get(created_by, "parentSketch", None, collector)
        fallback = created_by
    else:
        return None

    dimension = fallback
    if sketch is not None:
        key = _entity_key(sketch)
        index = dimension_indexes.get(key)
        if index is None:
            index = _index_sketch_dimensions(sketch, collector)
            dimension_indexes[key] = index
        dimension = _lookup_dimension(index, param) or fallback

    if dimension is not None:
        return _dimension_attachment(dimension, sketch, collector)
    return None


def _is_sketch_dimension_type(type_name):
    return bool(
        type_name
        and type_name.startswith("Sketch")
        and type_name.endswith("Dimension")
    )


def _entity_key(entity):
    token = safe.get_str(entity, "entityToken")
    if token:
        return ("token", token)
    return ("object", id(entity))


def _index_sketch_dimensions(sketch, collector):
    """Index one sketch once for this request; never cache Fusion proxies."""
    index = {"objects": {}, "tokens": {}, "names": {}}
    dimensions = safe.get(
        sketch, "sketchDimensions", None, collector, where="Sketch.sketchDimensions"
    )
    for dimension in safe.iterate(
        dimensions, collector, "Sketch.sketchDimensions"
    ):
        parameter = safe.get(
            dimension,
            "parameter",
            None,
            collector,
            where="SketchDimension.parameter",
        )
        if parameter is None:
            continue
        index["objects"][id(parameter)] = dimension
        token = safe.get_str(parameter, "entityToken")
        if token:
            index["tokens"][token] = dimension
        name = safe.get_str(parameter, "name")
        if name:
            # Model-parameter names are normally design-unique. If a future
            # Fusion build exposes duplicates inside one sketch, refuse the
            # name fallback rather than choosing one silently.
            if name in index["names"]:
                index["names"][name] = None
            else:
                index["names"][name] = dimension
    return index


def _lookup_dimension(index, param):
    dimension = index["objects"].get(id(param))
    if dimension is not None:
        return dimension
    token = safe.get_str(param, "entityToken")
    if token:
        dimension = index["tokens"].get(token)
        if dimension is not None:
            return dimension
    name = safe.get_str(param, "name")
    if name:
        return index["names"].get(name)
    return None


def _dimension_attachment(dimension, parent_sketch, collector):
    dimension_type = safe.short_type(dimension)
    supported = dimension_type in _DIMENSION_ENTITY_FIELDS
    node = {
        "type": dimension_type,
        "token": safe.get_str(dimension, "entityToken", None, collector),
        "parent_sketch": refs.entity_ref(parent_sketch),
        "is_driving": safe.get_bool(dimension, "isDriving", None, collector),
        "attachment_supported": supported,
    }

    if not supported:
        return safe.prune(node)

    if dimension_type == "SketchLinearDimension":
        orientation = safe.get(dimension, "orientation", None, collector)
        if orientation is not None:
            node["orientation"] = safe.enum_name(
                _DIMENSION_ORIENTATIONS,
                orientation,
                unknown_prefix="unknown_orientation",
            )

    for output_name, property_name in _DIMENSION_ENTITY_FIELDS[dimension_type]:
        entity = safe.get(dimension, property_name, None, collector)
        if entity is not None:
            # Sketch entities do not generally have display names. Suppress
            # expected-absence warnings while retaining type, token and context.
            node[output_name] = refs.entity_ref(entity)

    return safe.prune(node)
