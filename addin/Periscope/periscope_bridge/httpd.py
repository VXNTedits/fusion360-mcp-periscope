"""Loopback HTTP listener for the PERISCOPE bridge. Standard library only.

Contract (every endpoint is GET; every response is JSON):

    GET /health          always answers, even when Fusion's main thread is wedged
    GET /session         active + open documents, workspace, units, design type
    GET /tree            occurrence hierarchy
    GET /joints          joints and as-built joints
    GET /rigid_groups    rigid groups and their members
    GET /constraints     assembly constraints (Assemble > Joint/Constrain)
    GET /timeline        timeline items with health states
    GET /parameters      user and model parameters
    GET /measure         direct token-addressed distance/angle measurement
    GET /geometry_context evaluated bounds, transforms and plane context
    GET /selection       current UI selection
    GET /viewport        base64 PNG of the active viewport
    GET /probe           API-surface self-test (diagnostics)

Success:  {"ok": true,  "op": "...", "elapsed_ms": 12.3, "timings": {...}, "data": {...}}
Failure:  {"ok": false, "op": "...", "elapsed_ms": 12.3,
           "error": {"code": "...", "message": "...", "fix": "...", "detail": "..."}}

Authorisation: `Authorization: Bearer <token>` is required on every endpoint,
including /health. The token comes from a file written at install time.
"""

import hmac
import json
import socket
import threading
import time
from http import server as http_server
from urllib.parse import urlparse, parse_qs

from . import errors
from . import logsetup

LOG = logsetup.get("httpd")

SERVER_HEADER = "PERISCOPE"
MAX_BODY = 64 * 1024


class _Handler(http_server.BaseHTTPRequestHandler):
    # HTTP/1.1 so keep-alive works and curl does not stall on a closed socket.
    protocol_version = "HTTP/1.1"
    server_version = SERVER_HEADER
    sys_version = ""

    # -- plumbing ---------------------------------------------------------

    def log_message(self, fmt, *args):
        # BaseHTTPRequestHandler logs to stderr by default. Inside Fusion that
        # is at best invisible and at worst disruptive.
        LOG.debug("%s %s", self.address_string(), fmt % args)

    def log_error(self, fmt, *args):
        LOG.warning("%s %s", self.address_string(), fmt % args)

    def do_GET(self):  # noqa: N802 - BaseHTTPRequestHandler API
        started = time.time()
        parsed = urlparse(self.path)
        route = parsed.path.rstrip("/") or "/"
        op = self.server.routes.get(route)
        try:
            if op is None:
                raise errors.BridgeError(
                    errors.NOT_FOUND,
                    "No such PERISCOPE endpoint: {0}".format(route),
                    fix="Known endpoints: " + ", ".join(sorted(self.server.routes)),
                )
            self._authorise()
            params = _flatten_query(parse_qs(parsed.query, keep_blank_values=True))
            data, timings = self.server.execute(op, params)
            self._respond(200, _envelope(op, data, started, timings))
        except errors.BridgeError as exc:
            self._respond_error(op or route, exc, started)
        except (BrokenPipeError, ConnectionResetError):
            # The client hung up mid-response; nothing to say and nowhere to say it.
            LOG.debug("client disconnected during %s", route)
        except Exception as exc:  # noqa: BLE001
            LOG.exception("unhandled error serving %s", route)
            self._respond_error(
                op or route,
                errors.BridgeError(errors.INTERNAL, str(exc), detail=repr(exc)),
                started,
            )

    # PERISCOPE is strictly read-only: there is no write surface to gate, so no
    # method other than GET exists. Saying so plainly beats a 404, which would
    # imply the endpoint might appear later.
    def do_POST(self):  # noqa: N802
        self._reject_method()

    def do_PUT(self):  # noqa: N802
        self._reject_method()

    def do_PATCH(self):  # noqa: N802
        self._reject_method()

    def do_DELETE(self):  # noqa: N802
        self._reject_method()

    def _reject_method(self):
        # Drain the body first. With HTTP/1.1 keep-alive, responding and then
        # closing on an unread request body makes Windows send an RST, and the
        # client sees a connection abort instead of our 405.
        self._drain_body()
        self.close_connection = True
        self._respond(
            405,
            {
                "ok": False,
                "error": {
                    "code": errors.BAD_REQUEST,
                    "message": (
                        "PERISCOPE is read-only. Every endpoint is GET; there are no "
                        "write operations, and {0} is not accepted.".format(self.command)
                    ),
                },
            },
            close=True,
        )

    def _drain_body(self):
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except (TypeError, ValueError):
            return
        remaining = min(max(length, 0), MAX_BODY)
        while remaining > 0:
            chunk = self.rfile.read(min(remaining, 8192))
            if not chunk:
                break
            remaining -= len(chunk)

    # -- helpers ----------------------------------------------------------

    def _reject_browser(self):
        """Refuse anything that smells like a web page.

        A bearer token already stops a cross-origin browser request -- the
        browser cannot set an Authorization header cross-origin without a CORS
        preflight, and we answer no preflight. But DNS rebinding sidesteps
        origin checks entirely by making a malicious page's own origin resolve
        to 127.0.0.1, so a Host allow-list is the actual defence. No prior-art
        Fusion bridge does either; a localhost CAD endpoint deserves both.
        """
        origin = self.headers.get("Origin")
        if origin:
            raise errors.BridgeError(
                errors.AUTH_FAILED,
                "PERISCOPE does not accept requests carrying a browser Origin.",
                fix="This endpoint is for the local MCP server only, not for web pages.",
                detail="Origin: " + str(origin)[:200],
            )
        host = (self.headers.get("Host") or "").split(":")[0].strip("[]").lower()
        if host and host not in ("127.0.0.1", "localhost", "::1"):
            raise errors.BridgeError(
                errors.AUTH_FAILED,
                "PERISCOPE only answers requests addressed to localhost.",
                fix="Use http://127.0.0.1:{0}/ rather than a hostname.".format(self.server.server_address[1]),
                detail="Host: " + str(host)[:200],
            )

    def _authorise(self):
        self._reject_browser()
        expected = self.server.token_provider()
        if not expected:
            raise errors.BridgeError(
                errors.AUTH_FAILED,
                "The PERISCOPE bridge has no token configured, so it cannot authorise anything.",
            )
        header = self.headers.get("Authorization", "")
        prefix = "Bearer "
        presented = header[len(prefix):].strip() if header.startswith(prefix) else ""
        if not presented or not hmac.compare_digest(presented, expected):
            raise errors.BridgeError(errors.AUTH_FAILED)

    def _respond(self, status, payload, close=False):
        body = json.dumps(payload, ensure_ascii=False, default=_json_default).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        # This endpoint must never be embedded or cached anywhere.
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if close:
            self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)
        self.wfile.flush()

    def _respond_error(self, op, exc, started):
        payload = {
            "ok": False,
            "op": op,
            "elapsed_ms": _ms_since(started),
            "error": exc.to_dict(),
        }
        try:
            self._respond(errors.http_status(exc.code), payload)
        except (BrokenPipeError, ConnectionResetError):
            LOG.debug("client disconnected before error could be sent")


class BridgeHTTPServer(http_server.ThreadingHTTPServer):
    """Loopback-only threading HTTP server.

    `allow_reuse_address` is deliberately off. On Windows SO_REUSEADDR lets a
    second process bind a port another process is already listening on, which
    would let a stale add-in instance silently shadow a fresh one. We would
    rather fail loudly, per the spec's port-conflict failure mode.
    """

    allow_reuse_address = False
    daemon_threads = True
    # Keep the accept backlog small; this serves exactly one local client.
    request_queue_size = 8

    def __init__(self, host, port, executor, token_provider, routes):
        self.executor = executor
        self.token_provider = token_provider
        self.routes = routes
        super().__init__((host, port), _Handler)

    def execute(self, op, params):
        return self.executor(op, params)

    def handle_error(self, request, client_address):
        LOG.debug("connection error from %s", client_address, exc_info=True)


class Listener:
    """Owns the socket and the thread that serves it."""

    def __init__(self, host, port, executor, token_provider, routes):
        self.host = host
        self.port = port
        self._executor = executor
        self._token_provider = token_provider
        self._routes = routes
        self._httpd = None
        self._thread = None

    def start(self):
        try:
            self._httpd = BridgeHTTPServer(
                self.host, self.port, self._executor, self._token_provider, self._routes
            )
        except OSError as exc:
            # Spec failure mode: refuse to pretend we are up.
            raise errors.BridgeError(
                errors.INTERNAL,
                "PERISCOPE could not bind {0}:{1}.".format(self.host, self.port),
                fix=(
                    "Another process is already using port {0}. Stop it, or change "
                    '"port" in the PERISCOPE config.json and restart the add-in.'.format(self.port)
                ),
                detail="{0}: {1}".format(type(exc).__name__, exc),
            )
        self._thread = threading.Thread(
            target=self._httpd.serve_forever,
            kwargs={"poll_interval": 0.2},
            name="periscope-httpd",
            daemon=True,
        )
        self._thread.start()
        LOG.info("listening on http://%s:%s", self.host, self.port)

    def stop(self, timeout=5.0):
        """Shut the socket down completely.

        Fusion reloads add-ins poorly if sockets leak: the next Run would hit a
        port conflict and, because allow_reuse_address is off, refuse to start.
        """
        httpd, thread = self._httpd, self._thread
        self._httpd = self._thread = None
        if httpd is not None:
            # shutdown() waits on an Event that only serve_forever() ever sets.
            # Calling it when the serving thread never started blocks forever --
            # on Fusion's main thread, which means a hung Fusion. Verified
            # empirically against Fusion's bundled Python 3.14.0.
            if thread is not None and thread.is_alive():
                try:
                    httpd.shutdown()
                except Exception:  # noqa: BLE001
                    LOG.exception("httpd.shutdown() failed")
            else:
                LOG.warning("serving thread not alive; skipping shutdown() to avoid a deadlock")
            try:
                httpd.server_close()
            except Exception:  # noqa: BLE001
                LOG.exception("httpd.server_close() failed")
        if thread is not None and thread.is_alive():
            thread.join(timeout=timeout)
            if thread.is_alive():
                LOG.warning("httpd thread did not exit within %.1fs", timeout)
        LOG.info("listener stopped")

    def is_alive(self):
        return self._thread is not None and self._thread.is_alive()


def port_is_free(host, port):
    """Best-effort pre-flight check so we can log something useful."""
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        probe.settimeout(0.5)
        return probe.connect_ex((host, port)) != 0
    except OSError:
        return True
    finally:
        probe.close()


def _flatten_query(query):
    """`?a=1&a=2` keeps both, but every PERISCOPE parameter is scalar."""
    return {key: values[-1] for key, values in query.items() if values}


def _envelope(op, data, started, timings=None):
    payload = {"ok": True, "op": op, "elapsed_ms": _ms_since(started), "data": data}
    if timings:
        payload["timings"] = timings
    return payload


def _ms_since(started):
    return round((time.time() - started) * 1000.0, 1)


def _json_default(obj):
    """Last-ditch coercion so one odd value never fails a whole response."""
    if isinstance(obj, (bytes, bytearray)):
        return "<{0} bytes>".format(len(obj))
    if isinstance(obj, set):
        return sorted(obj)
    return "<unserialisable {0}>".format(type(obj).__name__)
