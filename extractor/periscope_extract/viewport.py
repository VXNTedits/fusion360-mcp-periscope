"""Viewport capture.

`Viewport.saveAsImageFile(filename, width, height) -> bool` is the only capture
route, and it writes to disk -- there is no in-memory variant. So the capture
goes to a temporary file, is read back as bytes, and the file is removed. The
camera is left exactly as it was: fitting the view would be a mutation of what
the user is looking at, and PERISCOPE does not touch the session.
"""

import base64
import os
import tempfile

from . import refs
from . import safe
from .enums import CAMERA_TYPES

# Cap on the long edge. Bigger costs tokens without helping an LLM see more.
MAX_DIMENSION = 1600


def capture_viewport(app, width=None, height=None, path=None, embed=True):
    collector = safe.Collector()
    viewport = safe.get(app, "activeViewport", collector=collector)
    if viewport is None:
        return {
            "saved": False,
            "error": "Fusion has no active viewport. Open a design document and try again.",
        }

    native_width = safe.get_num(viewport, "width", None, collector)
    native_height = safe.get_num(viewport, "height", None, collector)
    out_width, out_height, scaled = _dimensions(width, height, native_width, native_height)

    temporary = path is None
    if temporary:
        handle, path = tempfile.mkstemp(prefix="periscope_viewport_", suffix=".png")
        os.close(handle)
        # saveAsImageFile refuses to overwrite on some builds; hand it a free name.
        try:
            os.remove(path)
        except OSError:
            pass

    result = {
        "path": path,
        "width": out_width,
        "height": out_height,
        "viewport_size": safe.prune({"width": native_width, "height": native_height}) or None,
        "camera": _camera(safe.get(viewport, "camera", collector=collector), collector),
        "visual_style": safe.get(viewport, "visualStyle", None, collector),
    }
    if scaled:
        result["scaled_from_native"] = True

    ok = safe.call(
        viewport, "saveAsImageFile", path, int(out_width), int(out_height),
        default=False, collector=collector, where="Viewport",
    )
    if not ok or not os.path.exists(path):
        result["saved"] = False
        result["error"] = (
            "Fusion's Viewport.saveAsImageFile returned False. This usually means the "
            "viewport could not be rendered right now -- a command dialog may be open."
        )
        _cleanup(path if temporary else None)
        return safe.prune(result)

    result["saved"] = True
    try:
        size = os.path.getsize(path)
        result["bytes"] = size
        if embed:
            with open(path, "rb") as fh:
                result["png_base64"] = base64.b64encode(fh.read()).decode("ascii")
    except OSError as exc:
        result["error"] = "Captured the image but could not read it back: {0}".format(exc)
        result["saved"] = False
    finally:
        if temporary:
            _cleanup(path)
            result.pop("path", None)

    if collector.warnings:
        result["warnings"] = collector.as_list()
    return safe.prune(result)


def _dimensions(width, height, native_width, native_height):
    """Default to viewport-native, capped at MAX_DIMENSION on the long edge."""
    if width and height:
        return int(width), int(height), False
    base_w = int(native_width or 1280)
    base_h = int(native_height or 800)
    if width and not height:
        return int(width), max(1, int(base_h * (float(width) / max(base_w, 1)))), True
    if height and not width:
        return max(1, int(base_w * (float(height) / max(base_h, 1)))), int(height), True
    longest = max(base_w, base_h)
    if longest <= MAX_DIMENSION:
        return base_w, base_h, False
    scale = float(MAX_DIMENSION) / longest
    return max(1, int(base_w * scale)), max(1, int(base_h * scale)), True


def _camera(camera, collector):
    if camera is None:
        return None
    return safe.prune({
        "type": safe.enum_name(CAMERA_TYPES, safe.get(camera, "cameraType", None, collector)),
        "eye_cm": refs.point3d(safe.get(camera, "eye", collector=collector), collector),
        "target_cm": refs.point3d(safe.get(camera, "target", collector=collector), collector),
        "up_vector": refs.vector3d(safe.get(camera, "upVector", collector=collector), collector),
        "perspective_angle_rad": safe.get_num(camera, "perspectiveAngle", None, collector),
    }) or None


def _cleanup(path):
    if not path:
        return
    try:
        os.remove(path)
    except OSError:
        pass
