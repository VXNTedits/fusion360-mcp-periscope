"""Timeline extraction with health states.

The timeline is the authoritative record of what a design *did*, in order, and
its health states are where Fusion records the errors that the Browser only
hints at with a small icon. For the canonical diagnostic question -- "which
relationships are in error or conflict?" -- this and get_constraints are the two
halves of the answer.
"""

from . import refs
from . import safe

MAX_ITEMS = 3000


def extract_timeline(design):
    collector = safe.Collector()
    timeline = safe.get(design, "timeline", collector=collector)
    if timeline is None:
        return {
            "items": [],
            "supported": False,
            "note": (
                "This design has no timeline. Direct-modelling designs do not keep one; "
                "switch the design to parametric to get timeline history."
            ),
            "warnings": collector.as_list(),
        }

    count = safe.count_of(timeline, collector, "Timeline")
    marker = safe.get_num(timeline, "markerPosition", None, collector)
    if count is None:
        return {
            "items": [],
            "count": None,
            "marker_position": marker,
            "supported": False,
            "note": "Fusion exposes a timeline, but PERISCOPE could not read its item count.",
            "warnings": collector.as_list(),
        }

    items = []
    for index in range(min(count, MAX_ITEMS)):
        try:
            item = timeline.item(index)
            if item is None:
                items.append({
                    "index": index,
                    "health": "unreadable",
                    "is_healthy": None,
                    "error": "Fusion returned no timeline item for this index.",
                    "where": "timeline_item[{0}]".format(index),
                })
                continue
            items.append(_item(item, index, marker, collector))
        except Exception as exc:  # noqa: BLE001
            items.append(safe.error_node(
                "timeline_item[{0}]".format(index),
                exc,
                {"index": index, "health": "unreadable", "is_healthy": None},
            ))

    payload = {
        "items": items,
        "count": count,
        "marker_position": marker,
        "supported": True,
        "unhealthy": [i for i in items if isinstance(i, dict) and not i.get("is_healthy", True)],
        "suppressed": [
            safe.prune({"index": i.get("index"), "name": i.get("name")})
            for i in items if isinstance(i, dict) and i.get("is_suppressed")
        ],
        "rolled_back": [
            safe.prune({"index": i.get("index"), "name": i.get("name")})
            for i in items if isinstance(i, dict) and i.get("is_rolled_back")
        ],
    }
    if count > MAX_ITEMS:
        payload["truncated"] = "Reported the first {0} of {1} timeline items.".format(
            MAX_ITEMS, count
        )
    if collector.warnings:
        payload["warnings"] = collector.as_list()
    return payload


def _item(item, index, marker, collector):
    health = refs.health_of(item, collector, timeline_fallback=False)
    state = health.get("state") if health else None
    is_healthy = health.get("is_healthy") if health else None
    node = {
        "index": safe.get_num(item, "index", index, collector),
        "name": safe.get_str(item, "name", collector=collector),
        "health": state,
        "is_healthy": is_healthy,
        "message": (
            health.get("message") or health.get("reason") if health else None
        ),
        "is_suppressed": safe.get_bool(item, "isSuppressed", None, collector),
        "is_rolled_back": safe.get_bool(item, "isRolledBack", None, collector),
        "is_group": safe.get_bool(item, "isGroup", None, collector),
    }

    parent_group = safe.get(item, "parentGroup")
    if parent_group is not None:
        node["parent_group"] = safe.get_str(parent_group, "name")

    # `entity` is what the timeline item actually created. Reading it can fail
    # for a broken feature -- which is exactly the item we most want reported --
    # so a failure here degrades the node instead of dropping it.
    entity = safe.get(item, "entity", None, collector, where="TimelineObject.entity")
    if entity is not None:
        node["entity"] = refs.entity_ref(entity, collector)
        node["entity_type"] = safe.short_type(entity)
    else:
        node["entity"] = None

    if marker is not None and node.get("is_rolled_back") is None:
        # Fall back to the marker comparison when the property is unavailable.
        try:
            node["is_rolled_back"] = float(node["index"]) >= float(marker)
        except (TypeError, ValueError):
            pass

    result = safe.prune(node)
    if health is not None:
        # Keep an explicit null for unknown/suppressed/rolled-back health. It
        # must not silently become healthy merely because the enum is familiar.
        result["is_healthy"] = is_healthy
    return result
