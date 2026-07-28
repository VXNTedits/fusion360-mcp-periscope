"""Main-thread marshaling for the PERISCOPE bridge.

The single hard constraint of this project: the Fusion API may only be touched
from Fusion's main thread. The HTTP listener runs on a daemon thread, so every
request has to be handed across.

The mechanism is Fusion's CustomEvent:

    listener thread            main thread
    ---------------            -----------
    submit(op, params)
      -> enqueue request
      -> app.fireCustomEvent(EVENT_ID, request_id)
      -> wait on threading.Event  ......>  CustomEventHandler.notify fires
                                             pop request by id
                                             run handler  <-- the only place
                                                              adsk.* is touched
                                             store result, set the Event
      <- result or TimeoutError  <.....

If the main thread is blocked (modal dialog, long compute, cloud sync) the wait
expires and the caller gets `fusion_busy` instead of a hang. That distinction is
the whole point: users ask questions *while* mid-command.

Standard library only.
"""

import threading
import time
import traceback
import uuid

from . import errors
from . import logsetup

LOG = logsetup.get("marshal")

# Fusion identifies custom events by a global string id. Namespaced to avoid
# colliding with any other add-in the user may run.
EVENT_ID = "PeriscopeBridgeRequest"


class _Pending:
    __slots__ = ("op", "params", "event", "result", "error", "submitted_at", "started_at", "finished_at")

    def __init__(self, op, params):
        self.op = op
        self.params = params
        self.event = threading.Event()
        self.result = None
        self.error = None
        self.submitted_at = time.time()
        self.started_at = None
        self.finished_at = None


class Marshaller:
    """Owns the request table and the CustomEvent registration.

    One instance per add-in load. `start()` and `stop()` must both be called
    from the main thread; `submit()` is called from listener threads.
    """

    def __init__(self, adsk_core, app, handler_registry, timeout_s=10.0):
        self._adsk_core = adsk_core
        self._app = app
        self._registry = handler_registry
        self._timeout_s = float(timeout_s)

        self._pending = {}
        self._lock = threading.Lock()
        # v1 serialises work: one Fusion request in flight at a time. Fusion
        # gives us no concurrency to exploit anyway, and a queue of design
        # walks would just multiply the ways a slow request can wedge things.
        self._serialise = threading.Lock()

        self._event = None
        self._handler = None
        self._started = False
        self._stats = {"submitted": 0, "completed": 0, "timed_out": 0, "failed": 0}

    # -- lifecycle (main thread only) ------------------------------------

    def start(self):
        adsk_core = self._adsk_core

        marshaller = self

        class _Handler(adsk_core.CustomEventHandler):
            def notify(self, args):
                try:
                    marshaller._on_main_thread(args)
                except Exception:  # noqa: BLE001 - must never escape into Fusion
                    LOG.exception("custom event handler raised")

        # A stale registration survives a crashed add-in, so unregister first.
        try:
            self._app.unregisterCustomEvent(EVENT_ID)
        except Exception:  # noqa: BLE001
            pass

        self._event = self._app.registerCustomEvent(EVENT_ID)
        if self._event is None:
            raise RuntimeError("registerCustomEvent returned None for " + EVENT_ID)
        self._handler = _Handler()
        self._event.add(self._handler)
        self._started = True
        LOG.info("custom event registered: %s", EVENT_ID)

    def stop(self):
        # Release anyone still waiting so listener threads can exit promptly.
        with self._lock:
            self._started = False
            pending = list(self._pending.values())
            self._pending.clear()
        for req in pending:
            req.error = errors.BridgeError(
                errors.INTERNAL, "The PERISCOPE add-in stopped while this request was in flight."
            )
            req.event.set()

        try:
            if self._event is not None and self._handler is not None:
                self._event.remove(self._handler)
        except Exception:  # noqa: BLE001
            LOG.exception("failed to remove custom event handler")
        try:
            self._app.unregisterCustomEvent(EVENT_ID)
        except Exception:  # noqa: BLE001
            LOG.exception("failed to unregister custom event")
        self._event = None
        self._handler = None
        LOG.info("custom event unregistered: %s", EVENT_ID)

    # -- listener-thread side --------------------------------------------

    def submit(self, op, params, timeout_s=None):
        """Run `op` on Fusion's main thread and return its result.

        Raises BridgeError(fusion_busy) if the main thread does not get to it.
        """
        if not self._started:
            raise errors.BridgeError(
                errors.INTERNAL,
                "The PERISCOPE bridge is not fully started.",
                detail="Marshaller.submit called before start()",
            )

        timeout = self._timeout_s if timeout_s is None else float(timeout_s)
        deadline = time.time() + timeout

        # Wait for our turn, but never longer than the caller's budget.
        if not self._serialise.acquire(timeout=max(0.0, deadline - time.time())):
            self._stats["timed_out"] += 1
            raise errors.BridgeError(
                errors.FUSION_BUSY,
                "Another PERISCOPE request is still running inside Fusion.",
                detail="serialisation lock timeout after {0:.1f}s".format(timeout),
            )
        try:
            req = _Pending(op, params)
            request_id = uuid.uuid4().hex
            with self._lock:
                # stop() can run while this request is waiting for the
                # serialisation lock. Do not repopulate the request table after
                # stop() has cleared it and unregistered the custom event.
                if not self._started:
                    raise errors.BridgeError(
                        errors.INTERNAL,
                        "The PERISCOPE add-in stopped before this request could run.",
                    )
                self._pending[request_id] = req
                self._stats["submitted"] += 1

            try:
                # Fusion 2704 has been observed returning False here even when
                # it queues and delivers the event. The eventual callback (or
                # the bounded timeout) is the reliable acknowledgement.
                self._app.fireCustomEvent(EVENT_ID, request_id)
            except Exception as exc:  # noqa: BLE001
                with self._lock:
                    self._pending.pop(request_id, None)
                raise errors.BridgeError(
                    errors.INTERNAL,
                    "PERISCOPE could not hand the request to Fusion's main thread.",
                    detail="fireCustomEvent failed: {0}".format(exc),
                )
            remaining = max(0.0, deadline - time.time())
            if not req.event.wait(remaining):
                with self._lock:
                    self._pending.pop(request_id, None)
                self._stats["timed_out"] += 1
                LOG.warning("op=%s timed out after %.1fs", op, timeout)
                raise errors.BridgeError(
                    errors.FUSION_BUSY,
                    "Fusion did not respond within {0:.0f}s.".format(timeout),
                    detail=(
                        "The request was handed to Fusion's main thread but the main thread "
                        "never ran it. A modal dialog, an active command, a long compute or a "
                        "cloud sync will do this."
                    ),
                )

            if req.error is not None:
                self._stats["failed"] += 1
                raise req.error
            self._stats["completed"] += 1
            return req.result, _timings(req)
        finally:
            self._serialise.release()

    # -- main-thread side -------------------------------------------------

    def _on_main_thread(self, args):
        request_id = None
        try:
            request_id = args.additionalInfo
        except Exception:  # noqa: BLE001
            LOG.exception("could not read additionalInfo from custom event args")
            return
        with self._lock:
            req = self._pending.pop(request_id, None)
        if req is None:
            # The listener already gave up on this one; dropping it is correct.
            LOG.debug("custom event for unknown/expired request %s", request_id)
            return

        req.started_at = time.time()
        try:
            handler = self._registry.get(req.op)
            if handler is None:
                req.error = errors.BridgeError(
                    errors.BAD_REQUEST, "Unknown operation: {0}".format(req.op)
                )
            else:
                req.result = handler(req.params)
        except errors.BridgeError as exc:
            req.error = exc
        except Exception as exc:  # noqa: BLE001
            LOG.exception("op=%s failed on main thread", req.op)
            req.error = errors.BridgeError(
                errors.INTERNAL,
                "PERISCOPE hit an unexpected error inside Fusion: {0}".format(exc),
                detail=traceback.format_exc()[-4000:],
            )
        finally:
            req.finished_at = time.time()
            req.event.set()

    # -- introspection -----------------------------------------------------

    def stats(self):
        stats = dict(self._stats)
        with self._lock:
            stats["in_flight"] = len(self._pending)
        stats["event_id"] = EVENT_ID
        stats["timeout_s"] = self._timeout_s
        return stats


def _timings(req):
    now = time.time()
    queued = (req.started_at or now) - req.submitted_at
    ran = (req.finished_at or now) - (req.started_at or now)
    return {
        "queue_wait_ms": round(queued * 1000.0, 1),
        "main_thread_ms": round(ran * 1000.0, 1),
    }
