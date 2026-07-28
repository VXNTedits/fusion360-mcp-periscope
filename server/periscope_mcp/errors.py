"""The PERISCOPE error taxonomy, MCP-server side.

Mirrors addin/Periscope/periscope_bridge/errors.py. The codes cross the bridge
boundary verbatim; this module adds the client-only `bridge_unreachable` case
and the rendering that an LLM ultimately reads.

On the phrasing: these strings are surfaced to a language model that will
paraphrase them to someone sitting in front of Fusion, so they are written as
prose with the code in brackets rather than as a raw JSON blob. The MCP SDK's
v1.x line discards the structured `data` of an McpError raised inside a tool,
so anything the model needs has to survive in the message itself.
"""

BRIDGE_UNREACHABLE = "bridge_unreachable"
FUSION_BUSY = "fusion_busy"
NO_DOCUMENT = "no_document"
AUTH_FAILED = "auth_failed"
UNSUPPORTED = "unsupported"
NOT_FOUND = "not_found"
AMBIGUOUS_TOKEN = "ambiguous_token"
BAD_REQUEST = "bad_request"
INTERNAL = "internal"

DEFAULT_FIX = {
    BRIDGE_UNREACHABLE: (
        "Fusion isn't running, or the PERISCOPE add-in isn't started. "
        "In Fusion press Shift+S, open the Add-Ins tab, select PERISCOPE and click Run."
    ),
    FUSION_BUSY: (
        "Fusion didn't respond in time. A command dialog, a long compute or a cloud "
        "sync may be blocking it. Close any open dialog in Fusion and try again."
    ),
    NO_DOCUMENT: "Open a Fusion Design document and try again.",
    AUTH_FAILED: (
        "The PERISCOPE token is missing or does not match. Re-run install/install.py, "
        "then restart the add-in and this MCP client."
    ),
    UNSUPPORTED: "This Fusion build's API does not expose the requested information.",
    NOT_FOUND: "No entity or document matched the identifier you gave.",
    AMBIGUOUS_TOKEN: (
        "The entity token matches more than one live entity. Obtain a current, "
        "more specific token from Fusion and try again."
    ),
    BAD_REQUEST: "Check the tool arguments and use one of the documented values.",
    INTERNAL: "PERISCOPE hit an unexpected error. See the add-in log for detail.",
}


class PeriscopeError(Exception):
    def __init__(self, code, message, fix=None, detail=None):
        self.code = code or INTERNAL
        self.message = message
        self.fix = fix if fix is not None else DEFAULT_FIX.get(self.code)
        self.detail = detail
        super().__init__(message)

    def as_text(self):
        """The string an LLM will see and paraphrase. Lead with the code."""
        parts = ["[{0}] {1}".format(self.code, self.message)]
        if self.fix:
            parts.append("Fix: " + self.fix)
        if self.detail:
            parts.append("Detail: " + str(self.detail)[:600])
        return "\n".join(parts)

    def as_dict(self):
        payload = {"code": self.code, "message": self.message}
        if self.fix:
            payload["fix"] = self.fix
        if self.detail:
            payload["detail"] = str(self.detail)[:600]
        return payload
