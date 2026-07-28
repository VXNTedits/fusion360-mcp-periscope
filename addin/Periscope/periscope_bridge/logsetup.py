"""File logging for the PERISCOPE add-in. Standard library only.

Rules this module exists to enforce:
  * Never write to stdout/stderr. Fusion redirects those unpredictably and a
    stray print has been known to surface as a modal dialog.
  * Never touch adsk.* from a logging call. Logging happens on the HTTP
    listener thread as well as the main thread; the Fusion API is main-thread
    only, so log records must be plain data.
  * Survive a half-installed system. If the log directory cannot be created we
    fall back to a null handler rather than preventing the add-in from loading.
"""

import logging
import logging.handlers
import os
import threading

LOGGER_NAME = "periscope"
_LOCK = threading.Lock()
_CONFIGURED = False
_LOG_FILE = None

MAX_BYTES = 2 * 1024 * 1024
BACKUP_COUNT = 3
FORMAT = "%(asctime)s %(levelname)-7s [%(threadName)s] %(name)s: %(message)s"


def configure(log_dir, level="INFO", filename="addin.log"):
    """Idempotently attach a rotating file handler. Returns the log path or None."""
    global _CONFIGURED, _LOG_FILE
    with _LOCK:
        logger = logging.getLogger(LOGGER_NAME)
        if _CONFIGURED:
            return _LOG_FILE
        logger.setLevel(_level_of(level))
        # Do not let records escape to the root logger, whose handlers we do
        # not control inside Fusion.
        logger.propagate = False
        try:
            os.makedirs(log_dir, exist_ok=True)
            path = os.path.join(log_dir, filename)
            handler = logging.handlers.RotatingFileHandler(
                path, maxBytes=MAX_BYTES, backupCount=BACKUP_COUNT, encoding="utf-8"
            )
            handler.setFormatter(logging.Formatter(FORMAT))
            logger.addHandler(handler)
            _LOG_FILE = path
        except OSError:
            logger.addHandler(logging.NullHandler())
            _LOG_FILE = None
        _CONFIGURED = True
        return _LOG_FILE


def shutdown():
    """Detach and close handlers so a Stop/Run cycle does not duplicate output."""
    global _CONFIGURED, _LOG_FILE
    with _LOCK:
        logger = logging.getLogger(LOGGER_NAME)
        for handler in list(logger.handlers):
            logger.removeHandler(handler)
            try:
                handler.close()
            except Exception:
                pass
        _CONFIGURED = False
        _LOG_FILE = None


def get(name=None):
    if name:
        return logging.getLogger(LOGGER_NAME + "." + name)
    return logging.getLogger(LOGGER_NAME)


def log_file():
    return _LOG_FILE


def _level_of(level):
    if isinstance(level, int):
        return level
    return getattr(logging, str(level).upper(), logging.INFO)
