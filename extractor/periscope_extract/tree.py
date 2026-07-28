"""Occurrence hierarchy extraction.

The grounded flags are the point of this tool for assembly diagnosis: an
over-constrained assembly usually has a grounded component somewhere the user
forgot about, and "which things are grounded" is not a question the Browser
answers at a glance.
"""

import time

from . import refs
from . import safe

DEFAULT_MAX_DEPTH = 12
MAX_NODES = 4000
DETAILS = ("identity", "counts")
IDENTITY_BUDGET_SECONDS = 4.0

# A module-level alias keeps the production path as the standard-library
# monotonic clock while allowing deterministic tests without sleeping.
_monotonic = time.monotonic


class TreeRequestError(ValueError):
    """Bounded request error translated to HTTP 400 by the bridge."""

    code = "bad_request"


def extract_tree(design, max_depth=None, detail="identity"):
    if detail not in DETAILS:
        raise TreeRequestError(
            "detail must be 'identity' or 'counts', not {0!r}.".format(detail)
        )

    collector = safe.Collector()
    started = _monotonic() if detail == "identity" else None
    root = safe.get(design, "rootComponent", collector=collector)
    if root is None:
        return {"error": "Design has no root component.", "occurrences": []}

    limit = DEFAULT_MAX_DEPTH if max_depth is None else int(max_depth)
    budget = {
        "nodes": 0,
        "truncated_at_depth": False,
        "truncated_at_nodes": False,
        "truncated_at_time": False,
        "minimum_nodes_omitted": 0,
        "started": started,
        "deadline": (
            started + IDENTITY_BUDGET_SECONDS if started is not None else None
        ),
        "elapsed_seconds": None,
    }

    # Shape the root before traversal so a budget stop is followed only by
    # plain-Python response assembly, not another set of Fusion proxy reads.
    root_ref = safe.prune({
        "name": safe.get_str(root, "name", collector=collector),
        "token": safe.get_str(root, "entityToken", collector=collector),
        "part_number": safe.get_str(root, "partNumber", collector=collector),
        "description": safe.get_str(root, "description", collector=collector),
    })

    children = _walk(
        safe.get(root, "occurrences", collector=collector),
        depth=1, limit=limit, budget=budget, collector=collector, detail=detail,
    )

    payload = {
        "root": root_ref,
        "detail": detail,
        "max_depth": limit,
        "occurrence_count": budget["nodes"],
        "occurrences": children,
    }
    if detail == "counts":
        payload["total_occurrences"] = safe.count_of(
            safe.get(root, "allOccurrences", collector=collector), collector
        )
    if budget["truncated_at_depth"]:
        payload["truncated"] = (
            "Tree was cut off at depth {0}. Pass a larger `depth` to see further.".format(limit)
        )
    if budget["truncated_at_nodes"]:
        payload["truncated"] = (
            "Tree was cut off after {0} occurrences to keep the response usable.".format(MAX_NODES)
        )
    if budget["truncated_at_time"]:
        elapsed_ms = round((budget["elapsed_seconds"] or 0.0) * 1000.0, 1)
        message = (
            "Identity tree traversal stopped at its {0:.1f} second work budget "
            "after reporting {1} occurrences. This is a bounded partial response; "
            "retry after Fusion becomes less busy if the omitted hierarchy is needed."
        ).format(IDENTITY_BUDGET_SECONDS, budget["nodes"])
        payload["truncated"] = message
        payload["coverage"] = {
            "complete": False,
            "reason": "identity_time_budget",
            "reported_occurrences": budget["nodes"],
            "minimum_omitted_occurrences": budget["minimum_nodes_omitted"],
            "time_budget_seconds": IDENTITY_BUDGET_SECONDS,
            "elapsed_ms_at_stop": elapsed_ms,
        }
        collector.warn("assembly_tree.identity_budget", message=message)
    if collector.warnings:
        payload["warnings"] = collector.as_list()
    return payload


def _walk(occurrences, depth, limit, budget, collector, detail):
    return _walk_items(
        _occurrence_items(occurrences, collector, "Occurrences"),
        depth,
        limit,
        budget,
        collector,
        detail,
    )


def _walk_items(occurrences, depth, limit, budget, collector, detail):
    nodes = []
    for index, occurrence in enumerate(occurrences):
        if _identity_budget_exhausted(budget):
            budget["minimum_nodes_omitted"] += len(occurrences) - index
            break
        if budget["nodes"] >= MAX_NODES:
            budget["truncated_at_nodes"] = True
            break
        budget["nodes"] += 1
        try:
            nodes.append(_node(
                occurrence, depth, limit, budget, collector, detail
            ))
        except Exception as exc:  # noqa: BLE001
            nodes.append(safe.error_node("occurrence", exc))
    return nodes


def _identity_budget_exhausted(budget):
    deadline = budget.get("deadline")
    if deadline is None:
        return False
    if budget.get("truncated_at_time"):
        return True
    now = _monotonic()
    if now < deadline:
        return False
    budget["truncated_at_time"] = True
    budget["elapsed_seconds"] = max(0.0, now - budget["started"])
    return True


def _occurrence_items(occurrences, collector, where):
    """Snapshot a Fusion occurrence collection with the cheapest direct API.

    ``Occurrences.asArray`` crosses the Fusion proxy boundary once instead of
    reading ``count`` and then calling ``item`` for every child.  Some builds or
    collection shapes (notably older ``OccurrenceList`` implementations) do
    not expose it, so the established defensive iterator remains the fallback.
    """
    if occurrences is None:
        return []

    try:
        as_array = getattr(occurrences, "asArray")
    except AttributeError:
        as_array = None
    except Exception as exc:  # noqa: BLE001 - Fusion proxy boundary
        collector.warn("{0}.asArray".format(where), exc)
        as_array = None

    if callable(as_array):
        try:
            items = as_array()
            if items is not None:
                return [item for item in items if item is not None]
        except Exception as exc:  # noqa: BLE001 - Fusion proxy boundary
            collector.warn("{0}.asArray()".format(where), exc)

    return list(safe.iterate(occurrences, collector, where))


def _node(occurrence, depth, limit, budget, collector, detail):
    component = safe.get(occurrence, "component", collector=collector)
    node = {
        "name": safe.get_str(occurrence, "name", collector=collector),
        "path": safe.get_str(occurrence, "fullPathName", collector=collector),
        "token": safe.get_str(occurrence, "entityToken", collector=collector),
        "component": safe.prune({
            "name": safe.get_str(component, "name", collector=collector),
            "id": safe.get_str(component, "id", collector=collector),
            "part_number": safe.get_str(component, "partNumber", collector=collector),
            "token": safe.get_str(component, "entityToken", collector=collector),
        }) or None,
        # Both grounded flags matter and mean different things: `is_grounded`
        # is the padlock the user set, `is_ground_to_parent` is the newer
        # "fixed relative to its parent" state.
        "is_grounded": safe.get_bool(occurrence, "isGrounded", None, collector),
        "is_ground_to_parent": safe.get_bool(occurrence, "isGroundToParent", None, collector),
        "is_light_bulb_on": safe.get_bool(occurrence, "isLightBulbOn", None, collector),
        "is_visible": safe.get_bool(occurrence, "isVisible", None, collector),
        "is_referenced": safe.get_bool(occurrence, "isReferencedComponent", None, collector),
        "is_active": safe.get_bool(occurrence, "isActive", None, collector),
        "is_isolated": safe.get_bool(occurrence, "isIsolated", None, collector),
        "depth": depth,
    }

    if detail == "counts":
        # Counts rather than contents: the dedicated tools return the detail,
        # and duplicating it here would triple a large assembly tree's size.
        counts = safe.prune({
            "joints": safe.count_of(
                safe.get(occurrence, "joints", collector=collector), collector
            ),
            "as_built_joints": safe.count_of(
                safe.get(occurrence, "asBuiltJoints", collector=collector), collector
            ),
            "rigid_groups": safe.count_of(
                safe.get(occurrence, "rigidGroups", collector=collector), collector
            ),
            "bodies": safe.count_of(
                safe.get(occurrence, "bRepBodies", collector=collector), collector
            ),
        })
        counts = {key: value for key, value in counts.items() if value}
        if counts:
            node["contains"] = counts

        health = refs.health_of(occurrence, collector)
        if health:
            node["health"] = health

    children_collection = safe.get(occurrence, "childOccurrences", collector=collector)
    children = _occurrence_items(
        children_collection, collector, "Occurrence.childOccurrences"
    )
    child_count = len(children)
    if child_count:
        node["child_count"] = child_count
        if depth >= limit:
            budget["truncated_at_depth"] = True
            node["children_omitted"] = child_count
        else:
            reported_children = _walk_items(
                children,
                depth + 1,
                limit,
                budget,
                collector,
                detail,
            )
            node["children"] = reported_children
            if budget["truncated_at_time"] and len(reported_children) < child_count:
                node["children_omitted"] = child_count - len(reported_children)

    return safe.prune(node)
