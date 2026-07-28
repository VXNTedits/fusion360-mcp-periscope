"""Current UI selection.

The point of this tool is deixis: it lets the user say "what's wrong with
*this*?" after clicking something in Fusion, and have the answer be about the
thing they clicked. So the payload leads with what the entity is and where it
lives in the Browser, and follows with whatever context makes it addressable
again later.
"""

from . import refs
from . import safe

MAX_SELECTIONS = 200


def extract_selection(app):
    collector = safe.Collector()
    ui = safe.get(app, "userInterface", collector=collector)
    selections = safe.get(ui, "activeSelections", collector=collector)

    if selections is None:
        return {
            "selection": [],
            "count": 0,
            "note": "Fusion's selection set is unavailable.",
            "warnings": collector.as_list(),
        }

    count = safe.count_of(selections, collector) or 0
    items = []
    for index in range(min(count, MAX_SELECTIONS)):
        try:
            selection = safe.call(selections, "item", index, default=None)
            if selection is None:
                continue
            items.append(_selection(selection, collector))
        except Exception as exc:  # noqa: BLE001
            items.append(safe.error_node("selection[{0}]".format(index), exc))

    payload = {
        "selection": items,
        "count": count,
        "active_command": safe.get_str(ui, "activeCommand", collector=collector),
    }
    if count == 0:
        payload["note"] = "Nothing is selected in Fusion right now."
    if count > MAX_SELECTIONS:
        payload["truncated"] = "Reported the first {0} of {1} selected entities.".format(
            MAX_SELECTIONS, count
        )
    if collector.warnings:
        payload["warnings"] = collector.as_list()
    return payload


def _selection(selection, collector):
    entity = safe.get(selection, "entity", collector=collector)
    node = dict(refs.entity_ref(entity, collector) or {})
    node["object_type"] = safe.object_type(entity)

    # Walk up to the owning occurrence and component so the answer can be
    # phrased the way the Browser reads.
    context = safe.get(entity, "assemblyContext", collector=collector)
    if context is not None:
        node["occurrence"] = refs.occurrence_ref(context, collector)

    # `body` and `geometry` are subtype probes -- a ConstructionPlane has
    # neither -- so their absence is information, not a fault worth warning about.
    body = safe.get(entity, "body")
    if body is not None:
        node["body"] = safe.prune({
            "name": safe.get_str(body, "name"),
            "token": safe.get_str(body, "entityToken"),
        }) or None

    point = safe.get(selection, "point", collector=collector)
    coords = refs.point3d(point, collector)
    if coords:
        node["picked_point_cm"] = coords

    # Faces and edges have geometry worth naming: "the cylindrical face" is a
    # far more useful thing to tell a user than "BRepFace".
    geometry = safe.get(entity, "geometry")
    if geometry is not None:
        node["geometry_type"] = safe.short_type(geometry)

    return safe.prune(node)
