"""Fusion enum integer -> readable string maps.

Transcribed verbatim from the API stubs shipped with Fusion 2704.1.36
(%APPDATA%/Autodesk/Autodesk Fusion 360/API/Python/defs/adsk/fusion.py). The
values are stable across builds in practice, but `safe.enum_name` renders an
unrecognised integer as "unknown(N)" rather than dropping it, so a future build
that adds a member degrades to an honest answer instead of a silent one.

The strings are deliberately the plain nouns a user would say, not the API's
`RevoluteJointType` spelling: the consumer is an LLM writing prose for someone
looking at Fusion's Browser.
"""

# adsk.fusion.FeatureHealthStates
FEATURE_HEALTH = {
    0: "healthy",
    1: "warning",
    2: "error",
    3: "suppressed",
    4: "rolled_back",
    5: "unknown",
}
UNHEALTHY_STATES = ("warning", "error")

# adsk.fusion.JointTypes
JOINT_TYPES = {
    0: "rigid",
    1: "revolute",
    2: "slider",
    3: "cylindrical",
    4: "pin_slot",
    5: "planar",
    6: "ball",
    7: "inferred",
}

# adsk.fusion.JointDirections
JOINT_DIRECTIONS = {
    0: "x_axis",
    1: "y_axis",
    2: "z_axis",
    3: "custom",
}

# adsk.fusion.JointGeometryTypes
JOINT_GEOMETRY_TYPES = {
    0: "construction_point",
    1: "sketch_point",
    2: "brep_vertex",
    3: "brep_edge",
    4: "sketch_curve",
    5: "profile",
    6: "planar_brep_face",
    7: "non_planar_brep_face",
    8: "between_two_planes",
    9: "two_edge_intersection",
    10: "tangent_brep_face",
    11: "tangent_brep_face_edge",
}

# adsk.fusion.JointKeyPointTypes
JOINT_KEY_POINTS = {
    0: "start",
    1: "middle",
    2: "end",
    3: "center",
}

# adsk.fusion.DesignTypes
DESIGN_TYPES = {
    0: "direct",
    1: "parametric",
}

# adsk.core.CameraTypes
CAMERA_TYPES = {
    0: "orthographic",
    1: "perspective",
    2: "perspective_with_ortho_faces",
}


def health_of(state_value):
    """Map a FeatureHealthStates integer to its readable name."""
    from .safe import enum_name

    return enum_name(FEATURE_HEALTH, state_value, unknown_prefix="unknown_health")


def is_unhealthy(health_name):
    return health_name in UNHEALTHY_STATES


def health_flag(health_name):
    """Return True/False for known health, and None when Fusion is unsure."""
    if health_name == "healthy":
        return True
    if health_name in UNHEALTHY_STATES:
        return False
    return None
