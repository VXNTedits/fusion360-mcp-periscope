"""Entity references and value shaping.

Two ideas govern every payload PERISCOPE emits:

  * Name things the way the user sees them in Fusion's Browser -- display names
    and full occurrence paths -- because that is the vocabulary the
    conversation will be conducted in.
  * Carry `entityToken` alongside, because names are not unique and not stable,
    and `design.findEntityByToken` is the only reliable way to point at "that
    joint" two turns later.

Fusion's internal units are centimetres and radians regardless of what the
document displays, so every numeric value is emitted as both the raw internal
number and a formatted display string. Reporting only one of those has bitten
every CAD integration ever written.
"""

from . import safe

# Fusion's documented internal units. Verified against
# adsk.core.UnitsManager.internalUnits at runtime by probe_api().
INTERNAL_LENGTH_UNIT = "cm"
INTERNAL_ANGLE_UNIT = "rad"


def entity_ref(entity, collector=None, include_token=True):
    """A compact, stable reference to any Fusion entity.

    Returns None for a null entity so callers can `prune` the key away, which
    keeps "there is no second occurrence" distinguishable from "the second
    occurrence has no name".
    """
    if entity is None:
        return None
    ref = {
        "type": safe.short_type(entity),
        "name": safe.get_str(entity, "name", collector=collector),
    }
    if include_token:
        ref["token"] = safe.get_str(entity, "entityToken", collector=collector)
    # No collector on these two: most entity types legitimately lack them (a
    # BRepFace has no fullPathName), and warning about an expected absence
    # trains the reader to ignore the warnings list.
    path = safe.get_str(entity, "fullPathName")
    if path:
        ref["path"] = path
    # An entity inside an assembly carries the occurrence that scopes it; that
    # context is what disambiguates "Bracket:1/Bolt:3" from "Bracket:2/Bolt:3".
    context = safe.get(entity, "assemblyContext")
    if context is not None:
        ref["occurrence_path"] = safe.get_str(context, "fullPathName", collector=collector)
    valid = safe.get(entity, "isValid", None, collector)
    if valid is False:
        ref["is_valid"] = False
    return safe.prune(ref)


def occurrence_ref(occurrence, collector=None):
    """Occurrence references lead with the path: that is the Browser identity."""
    if occurrence is None:
        return None
    return safe.prune({
        "name": safe.get_str(occurrence, "name", collector=collector),
        "path": safe.get_str(occurrence, "fullPathName", collector=collector),
        "component": safe.get_str(
            safe.get(occurrence, "component", collector=collector), "name", collector=collector
        ),
        "token": safe.get_str(occurrence, "entityToken", collector=collector),
    })


def _read_health_state(entity, collector=None):
    """Read health without treating a genuinely absent property as a failure."""
    try:
        return getattr(entity, "healthState"), False
    except AttributeError:
        return None, False
    except Exception as exc:  # noqa: BLE001 - Fusion proxy reads can fail
        if collector is not None:
            collector.warn(
                "{0}.healthState".format(safe.short_type(entity) or type(entity).__name__),
                exc,
            )
        return None, True


def _read_timeline_object(entity, collector=None):
    """Read the optional fallback without hiding a failing Fusion proxy."""
    try:
        return getattr(entity, "timelineObject"), False
    except AttributeError:
        return None, False
    except Exception as exc:  # noqa: BLE001 - Fusion proxy reads can fail
        if collector is not None:
            collector.warn(
                "{0}.timelineObject".format(safe.short_type(entity) or type(entity).__name__),
                exc,
            )
        return None, True


def health_of(entity, collector=None, timeline_fallback=True):
    """Uniform health block for anything that can be unhealthy.

    Not every entity exposes health directly -- AsBuiltJoint and RigidGroup
    notably do not on this build -- so we fall back to the owning timeline
    object, and say which source the answer came from. An LLM told "health:
    error (via timeline)" can reason about the caveat; one handed a bare
    "error" cannot.
    """
    from .enums import FEATURE_HEALTH, health_flag

    # A missing healthState is normal for several entity types. A property that
    # exists but raises is different: report that uncertainty explicitly.
    raw, read_failed = _read_health_state(entity, collector)
    source = "entity"
    timeline_obj = None
    if raw is None and timeline_fallback:
        timeline_obj, timeline_object_failed = _read_timeline_object(entity, collector)
        read_failed = read_failed or timeline_object_failed
        if timeline_obj is not None:
            raw, timeline_read_failed = _read_health_state(timeline_obj, collector)
            read_failed = read_failed or timeline_read_failed
            source = "timeline"
    if raw is None:
        if read_failed:
            return {
                "state": "unreadable",
                "is_healthy": None,
                "reason": "Fusion could not return this entity's health state.",
            }
        return None

    state = safe.enum_name(FEATURE_HEALTH, raw, unknown_prefix="unknown_health")
    message = safe.get_str(entity, "errorOrWarningMessage")
    if not message and source == "timeline":
        message = safe.get_str(timeline_obj, "errorOrWarningMessage")

    block = {"state": state, "is_healthy": health_flag(state)}
    if message:
        block["message"] = message
    if source != "entity":
        block["source"] = source
    return block


def parameter_value(param, units_manager=None, collector=None, angle=False):
    """Shape a ModelParameter/UserParameter into value + expression + display.

    `expression` is the thing the user typed ("bolt_dia + 2 mm"); `value` is the
    internal number; `display` is what Fusion would print. All three matter for
    diagnosis: a constraint whose expression references a broken parameter looks
    fine if you only report the number.
    """
    if param is None:
        return None
    value = safe.get_num(param, "value", None, collector)
    unit = safe.get_str(param, "unit", None, collector)
    block = {
        "value": value,
        "expression": safe.get_str(param, "expression", None, collector),
        "unit": unit,
        "name": safe.get_str(param, "name", None, collector),
    }
    display = format_value(units_manager, value, unit, angle=angle)
    if display:
        block["display"] = display
    if unit not in (None, ""):
        block["internal_unit"] = INTERNAL_ANGLE_UNIT if angle else INTERNAL_LENGTH_UNIT
    result = safe.prune(block)
    return result or None


def format_value(units_manager, value, unit=None, angle=False):
    """Best-effort display string. Never raises; returns None if it cannot."""
    if units_manager is None or value is None or unit == "":
        return None
    units = unit or ("deg" if angle else "DefaultDistance")
    text = safe.call(
        units_manager, "formatValue", float(value), units, default=None
    )
    if text:
        return safe.truncate(text, 120)
    return None


def value_input_summary(value_input, collector=None):
    """ValueInput carries either a real or an expression; report whichever it has."""
    if value_input is None:
        return None
    return safe.prune({
        "real_value": safe.get_num(value_input, "realValue", None, collector),
        "expression": safe.get_str(value_input, "stringValue", None, collector),
    }) or None


def point3d(point, collector=None):
    if point is None:
        return None
    coords = [
        safe.get_num(point, axis, None, collector) for axis in ("x", "y", "z")
    ]
    if all(c is None for c in coords):
        return None
    return coords


def vector3d(vector, collector=None):
    return point3d(vector, collector)
