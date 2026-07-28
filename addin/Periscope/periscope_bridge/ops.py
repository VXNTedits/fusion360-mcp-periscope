"""The operation registry: the only place the bridge knows what a design is.

Every function here runs on Fusion's main thread, called from
`marshal.Marshaller._on_main_thread`. They are thin: resolve the document,
delegate to the extractor, return plain dicts. All Fusion-API knowledge lives
in `periscope_extract`; all threading and HTTP lives elsewhere.

Standard library only.
"""

import importlib
import json
import os
import sys

from . import errors
from . import logsetup

LOG = logsetup.get("ops")

# Modules eligible for dev-mode hot reload. Restricted to our own extractor
# package: this is a development affordance, not a code-execution surface.
_RELOADABLE_PREFIX = "periscope_extract"


class Ops:
    """Bound to a live Fusion Application; holds no design state between calls.

    Caching Fusion API *objects* across requests is a documented way to get
    stale-proxy crashes when the timeline changes, so nothing here outlives a
    single call.
    """

    def __init__(self, adsk_core, adsk_fusion, app, version_info, dev_mode=False, extractor_path=None):
        self._core = adsk_core
        self._fusion = adsk_fusion
        self._app = app
        self._version_info = version_info
        self._dev_mode = bool(dev_mode)
        self._extractor_path = extractor_path
        self._extract = None
        self._extract_error = None
        self._load_extractor()

    # -- extractor loading -------------------------------------------------

    def _load_extractor(self):
        # A configured extractor_path lets a developer point the installed
        # add-in at the working tree, so extractor edits need no reinstall and
        # no Fusion restart. The installer never writes this key.
        if self._extractor_path and os.path.isdir(self._extractor_path):
            if self._extractor_path in sys.path:
                sys.path.remove(self._extractor_path)
            sys.path.insert(0, self._extractor_path)
            LOG.info("extractor path override: %s", self._extractor_path)
        try:
            import periscope_extract  # noqa: PLC0415 - deliberately late

            self._extract = periscope_extract
            self._extract_error = None
            LOG.info("extractor loaded: version=%s", getattr(periscope_extract, "__version__", "?"))
        except Exception as exc:  # noqa: BLE001
            # A broken extractor must not stop the add-in from loading: /health
            # still has to answer so the failure is diagnosable from outside.
            self._extract = None
            self._extract_error = "{0}: {1}".format(type(exc).__name__, exc)
            LOG.exception("extractor failed to import")

    def _reload_extractor(self):
        names = [n for n in list(sys.modules) if n == _RELOADABLE_PREFIX or n.startswith(_RELOADABLE_PREFIX + ".")]
        # Reload deepest-first so parents pick up fresh children.
        for name in sorted(names, key=lambda n: -n.count(".")):
            try:
                importlib.reload(sys.modules[name])
            except Exception:  # noqa: BLE001
                LOG.exception("hot reload failed for %s", name)
                for stale in names:
                    sys.modules.pop(stale, None)
                break
        else:
            self._extract = sys.modules.get(_RELOADABLE_PREFIX)
            LOG.info("extractor hot-reloaded (%d modules)", len(names))
            return
        self._load_extractor()

    def _extractor(self):
        if self._dev_mode:
            self._reload_extractor()
        if self._extract is None:
            raise errors.BridgeError(
                errors.INTERNAL,
                "The PERISCOPE extractor module failed to load, so no design data can be read.",
                fix="Reinstall the add-in (install/install.py), then Stop and Run PERISCOPE in Fusion.",
                detail=self._extract_error,
            )
        return self._extract

    # -- document resolution ------------------------------------------------

    def _design(self, params):
        """Resolve the requested document to a Design, or raise a typed error."""
        extract = self._extractor()
        wanted = (params or {}).get("document")
        design, note = extract.resolve_design(self._app, wanted)
        if design is None:
            raise errors.BridgeError(
                errors.NOT_FOUND if wanted else errors.NO_DOCUMENT,
                note or "No Fusion Design is open.",
            )
        return design

    @staticmethod
    def _int_param(params, name, default=None, minimum=None, maximum=None):
        raw = (params or {}).get(name)
        if raw in (None, ""):
            return default
        try:
            value = int(raw)
        except (TypeError, ValueError):
            raise errors.BridgeError(
                errors.BAD_REQUEST, "Parameter '{0}' must be an integer, got {1!r}".format(name, raw)
            )
        if minimum is not None and value < minimum:
            value = minimum
        if maximum is not None and value > maximum:
            value = maximum
        return value

    @staticmethod
    def _list_param(params, name):
        """Decode one JSON-list query parameter without inventing a new wire shape."""
        raw = (params or {}).get(name)
        if raw in (None, ""):
            return None
        if isinstance(raw, list):
            return raw
        try:
            value = json.loads(raw)
        except (TypeError, ValueError) as exc:
            raise errors.BridgeError(
                errors.BAD_REQUEST,
                "Parameter '{0}' must be a JSON array of entity tokens.".format(name),
                detail=str(exc),
            )
        if not isinstance(value, list):
            raise errors.BridgeError(
                errors.BAD_REQUEST,
                "Parameter '{0}' must be a JSON array of entity tokens.".format(name),
            )
        return value

    @staticmethod
    def _raise_extractor_error(exc):
        """Translate a bounded extractor-domain error into the bridge taxonomy."""
        code = getattr(exc, "code", None)
        known = {
            errors.BAD_REQUEST,
            errors.NOT_FOUND,
            errors.AMBIGUOUS_TOKEN,
            errors.UNSUPPORTED,
        }
        if code not in known:
            raise exc
        raise errors.BridgeError(
            code,
            getattr(exc, "message", None) or str(exc),
            fix=getattr(exc, "fix", None),
            detail=getattr(exc, "detail", None),
        )

    # -- operations ---------------------------------------------------------

    def health(self, params):
        """Never raises. Reports what it could and could not determine."""
        payload = dict(self._version_info)
        payload["extractor_loaded"] = self._extract is not None
        if self._extract_error:
            payload["extractor_error"] = self._extract_error
        payload["dev_mode"] = self._dev_mode
        if self._extract is not None:
            try:
                payload.update(self._extract.health_snapshot(self._app))
            except Exception as exc:  # noqa: BLE001
                LOG.exception("health snapshot failed")
                payload["snapshot_error"] = "{0}: {1}".format(type(exc).__name__, exc)
        return payload

    def session(self, params):
        return self._extractor().extract_session(self._app)

    def tree(self, params):
        depth = self._int_param(params, "depth", default=None, minimum=1, maximum=64)
        detail = (params or {}).get("detail") or "identity"
        try:
            return self._extractor().extract_tree(
                self._design(params), max_depth=depth, detail=detail
            )
        except Exception as exc:  # noqa: BLE001 - typed extractor boundary
            self._raise_extractor_error(exc)

    def joints(self, params):
        return self._extractor().extract_joints(self._design(params))

    def rigid_groups(self, params):
        return self._extractor().extract_rigid_groups(self._design(params))

    def constraints(self, params):
        return self._extractor().extract_constraints(self._design(params))

    def timeline(self, params):
        return self._extractor().extract_timeline(self._design(params))

    def parameters(self, params):
        return self._extractor().extract_parameters(self._design(params))

    def measure(self, params):
        extract = self._extractor()
        design = self._design(params)
        try:
            return extract.measure(
                self._app,
                design,
                (params or {}).get("kind"),
                (params or {}).get("entity_token_one"),
                (params or {}).get("entity_token_two"),
                (params or {}).get("entity_token_three"),
                document_name=(params or {}).get("document"),
            )
        except Exception as exc:  # noqa: BLE001 - typed extractor boundary
            self._raise_extractor_error(exc)

    def geometry_context(self, params):
        extract = self._extractor()
        tokens = self._list_param(params, "entity_tokens")
        if tokens is not None and len(tokens) > 32:
            raise errors.BridgeError(
                errors.BAD_REQUEST,
                "At most 32 entity tokens can be requested at once.",
                detail={"received": len(tokens), "maximum": 32},
            )
        try:
            return extract.extract_geometry_context(
                self._design(params),
                entity_tokens=tokens,
                precision=(params or {}).get("precision") or "precise",
            )
        except Exception as exc:  # noqa: BLE001 - typed extractor boundary
            self._raise_extractor_error(exc)

    def selection(self, params):
        return self._extractor().extract_selection(self._app)

    def viewport(self, params):
        width = self._int_param(params, "width", default=None, minimum=64, maximum=4096)
        height = self._int_param(params, "height", default=None, minimum=64, maximum=4096)
        return self._extractor().capture_viewport(self._app, width=width, height=height)

    def probe(self, params):
        """Exercise every API surface the extractor relies on and report results.

        This is the risk-killer the spec's Phase 0 asks for, delivered as an
        endpoint instead of a script: one add-in load answers every "does this
        property exist on this build?" question at once.
        """
        return self._extractor().probe_api(self._app)

    # -- registry -----------------------------------------------------------

    def registry(self):
        return {
            "health": self.health,
            "session": self.session,
            "tree": self.tree,
            "joints": self.joints,
            "rigid_groups": self.rigid_groups,
            "constraints": self.constraints,
            "timeline": self.timeline,
            "parameters": self.parameters,
            "measure": self.measure,
            "geometry_context": self.geometry_context,
            "selection": self.selection,
            "viewport": self.viewport,
            "probe": self.probe,
        }


ROUTES = {
    "/health": "health",
    "/session": "session",
    "/tree": "tree",
    "/joints": "joints",
    "/rigid_groups": "rigid_groups",
    "/constraints": "constraints",
    "/timeline": "timeline",
    "/parameters": "parameters",
    "/measure": "measure",
    "/geometry_context": "geometry_context",
    "/selection": "selection",
    "/viewport": "viewport",
    "/probe": "probe",
}
