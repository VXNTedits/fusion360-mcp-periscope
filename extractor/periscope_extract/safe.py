"""Defensive access helpers for the Fusion API.

The governing rule from the spec: a design with one broken feature must still be
inspectable, because that broken feature is usually exactly what the user is
asking about. So every read of a Fusion property is wrapped, and a failure
becomes an inline error node rather than a failed payload.

Standard library only. No adsk import at module scope -- this module is
imported by unit tests that run outside Fusion.
"""

import traceback

# Truncate anything pathological before it reaches an LLM context window.
MAX_STR = 4000
MAX_LIST = 2000


class Collector:
    """Accumulates non-fatal problems encountered while walking a design.

    The extractor threads one of these through a whole extraction so the
    resulting payload can carry an honest `warnings` list instead of silently
    dropping entities.
    """

    def __init__(self):
        self.warnings = []

    def warn(self, where, exc=None, message=None):
        entry = {"where": where}
        if message:
            entry["message"] = message
        if exc is not None:
            entry["error"] = exception_summary(exc)
        self.warnings.append(entry)
        return entry

    def as_list(self):
        return list(self.warnings)


def exception_summary(exc):
    return "{0}: {1}".format(type(exc).__name__, truncate(str(exc), 500))


def error_node(where, exc, extra=None):
    """The inline `{"error": ...}` node the spec mandates for a failed entity."""
    node = {
        "error": exception_summary(exc),
        "where": where,
        "traceback": truncate(traceback.format_exc(), 2000),
    }
    if extra:
        node.update(extra)
    return node


def mark(collector):
    """Snapshot a collector's position so a later `unreadable_node` can attribute
    warnings to one entity."""
    return len(collector.warnings) if collector is not None else 0


def unreadable_node(kind, entity, collector, since):
    """An explicit "could not read this" node.

    `safe.get` never raises, so an entity whose every property fails produces a
    node that is merely *empty* -- which reads like "this joint has no name"
    rather than "PERISCOPE could not see this joint at all". Those must not look
    the same, so a node with nothing identifiable in it gets replaced by this.
    """
    warnings = collector.warnings[since:] if collector is not None else []
    return prune({
        "error": "Nothing on this {0} could be read from the Fusion API.".format(kind),
        "where": kind,
        "object_type": object_type(entity),
        "failures": [w.get("error") or w.get("message") for w in warnings][:12],
    })


def is_identifiable(node):
    """Did we get anything that lets a human or an LLM refer to this thing?"""
    if not isinstance(node, dict):
        return False
    return bool(node.get("name") or node.get("token") or node.get("path"))


def truncate(value, limit=MAX_STR):
    if value is None:
        return None
    text = value if isinstance(value, str) else str(value)
    if len(text) <= limit:
        return text
    return text[:limit] + "...[truncated {0} chars]".format(len(text) - limit)


def get(obj, name, default=None, collector=None, where=None):
    """Read `obj.name`, converting any failure into `default`.

    Fusion properties raise RuntimeError surprisingly often -- a stale proxy, an
    entity whose owning feature errored, a property that is only meaningful for
    some subtypes. None of those should abort an extraction.
    """
    if obj is None:
        return default
    try:
        value = getattr(obj, name)
    except Exception as exc:  # noqa: BLE001 - deliberate catch-all at the API boundary
        if collector is not None:
            collector.warn("{0}.{1}".format(where or _type_name(obj), name), exc)
        return default
    return value


def call(obj, name, *args, **kwargs):
    """Call `obj.name(*args)`, returning `default=` (kwarg) on any failure."""
    default = kwargs.pop("default", None)
    collector = kwargs.pop("collector", None)
    where = kwargs.pop("where", None)
    if obj is None:
        return default
    try:
        method = getattr(obj, name)
    except Exception as exc:  # noqa: BLE001
        if collector is not None:
            collector.warn("{0}.{1}".format(where or _type_name(obj), name), exc)
        return default
    try:
        return method(*args, **kwargs)
    except Exception as exc:  # noqa: BLE001
        if collector is not None:
            collector.warn("{0}.{1}()".format(where or _type_name(obj), name), exc)
        return default


def get_str(obj, name, default=None, collector=None, where=None):
    value = get(obj, name, default, collector, where)
    if value is None:
        return default
    return truncate(value if isinstance(value, str) else str(value))


def get_bool(obj, name, default=None, collector=None, where=None):
    value = get(obj, name, default, collector, where)
    if value is None:
        return default
    try:
        return bool(value)
    except Exception:  # noqa: BLE001
        return default


def get_num(obj, name, default=None, collector=None, where=None):
    value = get(obj, name, default, collector, where)
    if value is None:
        return default
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    if number != number or number in (float("inf"), float("-inf")):
        # JSON has no NaN/Infinity; emitting them produces invalid documents
        # that some MCP clients reject outright.
        return None
    return number


def iterate(collection, collector=None, where=None, limit=MAX_LIST):
    """Yield items from a Fusion collection or a plain list.

    Both shapes turn up in the same extractor call: `Component.joints` is a
    Fusion collection with `count`/`item(i)`, while `Component.allJoints` is a
    plain `list[Joint]`. Index access is preferred over `__iter__` because the
    iterator protocol misbehaves on some proxy objects and because indexing
    lets a single bad element be skipped instead of aborting the walk.
    """
    if collection is None:
        return
    if isinstance(collection, (list, tuple)):
        for index, item in enumerate(collection):
            if index >= limit:
                if collector is not None:
                    collector.warn(
                        where or "sequence",
                        message="truncated at {0} of {1} items".format(limit, len(collection)),
                    )
                return
            if item is not None:
                yield item
        return

    count = get(collection, "count", None, collector, where)
    if count is None:
        try:
            count = len(collection)
        except Exception:  # noqa: BLE001
            count = None
    getter = getattr(collection, "item", None)
    if count is None or not callable(getter):
        # No usable index access: fall back to the iterator protocol.
        try:
            for index, item in enumerate(collection):
                if index >= limit:
                    return
                if item is not None:
                    yield item
        except Exception as exc:  # noqa: BLE001
            if collector is not None:
                collector.warn("{0}.__iter__".format(where or "collection"), exc)
        return
    try:
        count = int(count)
    except (TypeError, ValueError):
        return
    for index in range(min(count, limit)):
        try:
            item = getter(index)
        except Exception as exc:  # noqa: BLE001
            if collector is not None:
                collector.warn("{0}.item({1})".format(where or "collection", index), exc)
            continue
        if item is not None:
            yield item
    if count > limit and collector is not None:
        collector.warn(
            where or "collection",
            message="truncated at {0} of {1} items".format(limit, count),
        )


def count_of(collection, collector=None, where=None):
    if collection is None:
        return None
    if isinstance(collection, (list, tuple)):
        return len(collection)
    value = get(collection, "count", None, collector, where)
    if value is None:
        try:
            return len(collection)
        except Exception:  # noqa: BLE001
            return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def enum_name(enum_map, value, unknown_prefix="unknown"):
    """Map a Fusion integer enum to a readable string, honestly.

    Returning `"unknown(7)"` rather than `None` matters: an LLM reading the
    payload can tell the difference between "this Fusion build produced a value
    PERISCOPE does not know" and "this field is absent".
    """
    if value is None:
        return None
    try:
        key = int(value)
    except (TypeError, ValueError):
        return truncate(str(value), 100)
    name = enum_map.get(key)
    if name is not None:
        return name
    return "{0}({1})".format(unknown_prefix, key)


def object_type(obj):
    """Fusion's own class name for an entity, e.g. 'adsk::fusion::Joint'."""
    if obj is None:
        return None
    try:
        return truncate(obj.objectType, 200)
    except Exception:  # noqa: BLE001
        return _type_name(obj)


def short_type(obj):
    """The trailing segment of objectType: 'Joint', 'BRepFace', ..."""
    full = object_type(obj)
    if not full:
        return None
    return full.rsplit("::", 1)[-1]


def _type_name(obj):
    try:
        return type(obj).__name__
    except Exception:  # noqa: BLE001
        return "object"


def prune(mapping):
    """Drop keys whose value is None, so payloads stay readable.

    False, 0 and "" are kept: they are meaningful answers. Only "we could not
    determine this" is dropped.
    """
    return {key: value for key, value in mapping.items() if value is not None}
