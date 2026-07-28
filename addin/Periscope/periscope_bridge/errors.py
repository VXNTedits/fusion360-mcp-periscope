"""The PERISCOPE error taxonomy.

These codes cross the bridge boundary verbatim and are surfaced to the LLM, so
they are part of the product's UX, not an implementation detail. Every error
carries a `fix` string written for a human sitting in front of Fusion.

!!! The code strings and their meanings are mirrored in
    server/periscope_mcp/errors.py. Keep the two lists in step.
"""

# The bridge process could not be reached at all. Only the MCP server can
# raise this one -- if you are inside the add-in, the bridge is by definition up.
BRIDGE_UNREACHABLE = "bridge_unreachable"
# Fusion accepted the request but its main thread did not run our handler in
# time. Almost always a modal dialog or a long compute.
FUSION_BUSY = "fusion_busy"
# No document open, or the open document is not a Fusion Design.
NO_DOCUMENT = "no_document"
# Missing or wrong bearer token.
AUTH_FAILED = "auth_failed"
# The Fusion API on this build cannot answer the question honestly.
UNSUPPORTED = "unsupported"
# Named document/entity does not exist.
NOT_FOUND = "not_found"
# An opaque entity token resolved to more than one live Fusion entity. This can
# happen after operations such as split; choosing one would make a measurement
# look exact while addressing the wrong geometry.
AMBIGUOUS_TOKEN = "ambiguous_token"
# Malformed or unsupported argument shape.
BAD_REQUEST = "bad_request"
# Anything unexpected. Carries a traceback in `detail`.
INTERNAL = "internal"

HTTP_STATUS = {
    AUTH_FAILED: 401,
    BAD_REQUEST: 400,
    NOT_FOUND: 404,
    AMBIGUOUS_TOKEN: 409,
    NO_DOCUMENT: 409,
    UNSUPPORTED: 501,
    FUSION_BUSY: 503,
    INTERNAL: 500,
}

DEFAULT_FIX = {
    BRIDGE_UNREACHABLE: (
        "Fusion isn't running, or the PERISCOPE add-in isn't started. "
        "In Fusion press Shift+S, open the Add-Ins tab, select PERISCOPE and click Run."
    ),
    FUSION_BUSY: (
        "Fusion didn't respond in time. A command dialog, a long compute or a cloud "
        "sync may be blocking it. Close any open dialog in Fusion and try again."
    ),
    NO_DOCUMENT: (
        "Open a Fusion Design document (not a drawing or an empty session) and try again."
    ),
    AUTH_FAILED: (
        "The PERISCOPE token file is missing or does not match. "
        "Re-run install/install.py, then restart the add-in and the MCP client."
    ),
    UNSUPPORTED: "This Fusion build's API does not expose the requested information.",
    NOT_FOUND: "No entity or document matched the identifier you gave.",
    AMBIGUOUS_TOKEN: (
        "The entity token matches more than one live entity. Obtain a current, "
        "more specific token from Fusion and try again."
    ),
    BAD_REQUEST: "Check the tool arguments and use one of the documented values.",
    INTERNAL: "PERISCOPE hit an unexpected error. See `detail` and the add-in log.",
}


class BridgeError(Exception):
    """Raised inside the add-in; serialised into the error envelope."""

    def __init__(self, code, message=None, fix=None, detail=None):
        self.code = code
        self.message = message or DEFAULT_FIX.get(code, code)
        self.fix = fix if fix is not None else DEFAULT_FIX.get(code, "")
        self.detail = detail
        super().__init__(self.message)

    def to_dict(self):
        out = {"code": self.code, "message": self.message}
        if self.fix:
            out["fix"] = self.fix
        if self.detail:
            out["detail"] = self.detail
        return out


def error_payload(code, message=None, fix=None, detail=None):
    return BridgeError(code, message, fix, detail).to_dict()


def http_status(code):
    return HTTP_STATUS.get(code, 500)
