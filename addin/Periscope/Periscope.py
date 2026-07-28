"""PERISCOPE - read-only live-session bridge for Autodesk Fusion.

Fusion loads this file and calls run(context) / stop(context). Everything of
substance lives in the `periscope_bridge` package next to it; this file only
makes sure a failure produces a message a human can act on rather than a silent
no-op.

Imports here are *relative*, matching Autodesk's own add-in template. That is
load-bearing: on a Stop/Run cycle Fusion purges the entry module and the modules
imported relatively from it, but absolutely-imported modules stay cached and go
stale. `addin.stop()` also purges explicitly, so a reload is clean either way.

Standard library only: Fusion updates can repave the embedded interpreter and
its site-packages, so the add-in must never depend on anything installed.
"""

import os
import sys
import traceback

_HERE = os.path.dirname(os.path.abspath(__file__))

# The extractor ships inside this folder and is imported by absolute name, so
# the folder has to be importable in its own right.
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)


def _bridge():
    """Import the bridge package, relatively if Fusion gave us a package context.

    Fusion loads an add-in folder as a package (that is why Autodesk's own
    template can write `from . import commands`), and the relative form is what
    gets us Fusion's module purge on Stop/Run. But the loader is undocumented,
    so the absolute form is kept as a fallback: `addin.stop()` purges our
    modules explicitly, which makes reloads clean either way.
    """
    try:
        from .periscope_bridge import addin  # noqa: PLC0415

        return addin
    except ImportError:
        from periscope_bridge import addin  # noqa: PLC0415

        return addin


def run(context):
    try:
        _bridge().start(context)
    except Exception:  # noqa: BLE001
        _report_failure("start")


def stop(context):
    try:
        _bridge().stop(context)
    except Exception:  # noqa: BLE001
        _report_failure("stop")


def _report_failure(phase):
    """Tell the user, in the one place they are guaranteed to be looking.

    A message box is normally the wrong choice for an add-in, but this path is
    only reached when PERISCOPE could not come up at all -- in which case the
    log file the user would otherwise consult may not exist yet.
    """
    detail = "PERISCOPE failed to {0}.\n\n{1}".format(phase, traceback.format_exc())
    try:
        _bridge()  # ensure the package is importable before asking it to log
        from periscope_bridge import logsetup  # noqa: PLC0415

        logsetup.get("entry").error(detail)
    except Exception:  # noqa: BLE001
        pass
    try:
        with open(os.path.join(_HERE, "periscope_startup_error.log"), "a", encoding="utf-8") as fh:
            fh.write(detail + "\n" + "-" * 70 + "\n")
    except Exception:  # noqa: BLE001
        pass
    if phase == "start":
        try:
            import adsk.core

            adsk.core.Application.get().userInterface.messageBox(detail, "PERISCOPE")
        except Exception:  # noqa: BLE001
            pass
