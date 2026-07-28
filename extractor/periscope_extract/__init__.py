"""PERISCOPE extractor: live Fusion design state -> plain JSON-safe dicts.

This package holds all of PERISCOPE's Fusion-API knowledge and none of its
infrastructure. No threading, no HTTP, no MCP. Every function takes live Fusion
objects and returns dicts, which makes the whole layer runnable from a plain
Fusion script (see scripts/PeriscopeDump) as well as from the add-in bridge.

Two invariants hold throughout:

  * **Read-only.** Nothing here calls a setter, a `deleteMe`, a `rollTo`, or any
    other mutating method. That is a property of the code, not a runtime flag.
  * **Defensive.** A single entity that fails to serialise becomes an inline
    `{"error": ...}` node. A design with one broken feature stays inspectable,
    because that broken feature is usually the thing being asked about.

Standard library only -- this runs inside Fusion's embedded interpreter.
"""

from .constraints import extract_constraints
from .groups import extract_rigid_groups
from .geometry import extract_geometry_context
from .joints import extract_joints
from .measurement import measure
from .params import extract_parameters
from .probe import probe_api
from .selection import extract_selection
from .session import extract_session, health_snapshot, resolve_design
from .timeline import extract_timeline
from .tree import extract_tree
from .viewport import capture_viewport

__version__ = "1.1.0"

# Verified against this Fusion build; recorded so a payload can be traced back
# to the API surface it was written for.
VERIFIED_AGAINST = {
    "fusion_api_version": "2704.1.36",
    "embedded_python": "3.14.0",
}

__all__ = [
    "extract_constraints",
    "extract_geometry_context",
    "extract_joints",
    "extract_parameters",
    "extract_rigid_groups",
    "extract_selection",
    "extract_session",
    "extract_timeline",
    "extract_tree",
    "capture_viewport",
    "health_snapshot",
    "measure",
    "probe_api",
    "resolve_design",
    "__version__",
    "VERIFIED_AGAINST",
]
