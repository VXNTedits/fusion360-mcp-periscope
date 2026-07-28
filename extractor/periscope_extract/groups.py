"""Rigid group extraction.

RigidGroup exposes no `healthState` on this Fusion build, so health comes from
the owning timeline object and is tagged `source: timeline`. It also has no
`isIncludeChildren` getter -- that flag is write-only via `setOccurrences` --
so membership is reported as the resolved occurrence list rather than as the
rule that produced it.
"""

from . import refs
from . import safe


def extract_rigid_groups(design):
    collector = safe.Collector()
    root = safe.get(design, "rootComponent", collector=collector)
    groups_source = safe.get(root, "allRigidGroups", None, collector)

    groups = []
    for group in safe.iterate(groups_source, collector, "allRigidGroups"):
        since = safe.mark(collector)
        try:
            node = _group(group, collector)
        except Exception as exc:  # noqa: BLE001
            groups.append(safe.error_node("rigid_group", exc))
            continue
        if not safe.is_identifiable(node):
            node = safe.unreadable_node("rigid_group", group, collector, since)
        groups.append(node)

    payload = {
        "rigid_groups": groups,
        "count": len(groups),
        "supported": groups_source is not None,
        "unhealthy": _unhealthy(groups),
        # Two rigid groups sharing a member is a classic source of the
        # over-constraint errors this tool exists to diagnose, so it is
        # computed here rather than left for the LLM to spot.
        "shared_members": _shared_members(groups),
    }
    if groups_source is None:
        payload["note"] = "Fusion could not return the allRigidGroups collection."
    if collector.warnings:
        payload["warnings"] = collector.as_list()
    return payload


def _group(group, collector):
    members = []
    for occurrence in safe.iterate(
        safe.get(group, "occurrences", collector=collector), collector, "RigidGroup.occurrences"
    ):
        ref = refs.occurrence_ref(occurrence, collector)
        if ref:
            ref["is_grounded"] = safe.get_bool(occurrence, "isGrounded", None, collector)
            members.append(safe.prune(ref))

    node = {
        "name": safe.get_str(group, "name", collector=collector),
        "token": safe.get_str(group, "entityToken", collector=collector),
        "type": "rigid_group",
        "is_suppressed": safe.get_bool(group, "isSuppressed", None, collector),
        "is_visible": safe.get_bool(group, "isVisible", None, collector),
        "parent_component": safe.get_str(
            safe.get(group, "parentComponent", collector=collector), "name", collector=collector
        ),
        "occurrence_path": safe.get_str(
            safe.get(group, "assemblyContext", collector=collector),
            "fullPathName", collector=collector,
        ),
        "members": members,
        "member_count": len(members),
    }

    health = refs.health_of(group, collector)
    if health:
        node["health"] = health

    timeline_obj = safe.get(group, "timelineObject", collector=collector)
    node["timeline_index"] = safe.get_num(timeline_obj, "index", None, collector)

    grounded = [m.get("path") for m in members if m.get("is_grounded")]
    if grounded:
        # A grounded member makes the whole group immovable, which is rarely
        # what someone expects when a constraint then refuses to solve.
        node["contains_grounded"] = grounded

    return safe.prune(node)


def _shared_members(groups):
    seen = {}
    for group in groups:
        if not isinstance(group, dict):
            continue
        name = group.get("name")
        for member in group.get("members") or []:
            path = member.get("path")
            if not path:
                continue
            seen.setdefault(path, []).append(name)
    return [
        {"occurrence_path": path, "in_groups": names}
        for path, names in sorted(seen.items())
        if len(names) > 1
    ]


def _unhealthy(groups):
    out = []
    for group in groups:
        if not isinstance(group, dict):
            continue
        health = group.get("health")
        if not health or health.get("is_healthy", True):
            continue
        out.append(safe.prune({
            "name": group.get("name"),
            "token": group.get("token"),
            "state": health.get("state"),
            "message": health.get("message"),
        }))
    return out
