"""PERISCOPE Phase 0 dump script - the debug tool of last resort.

A plain Fusion *script* (not an add-in): the user selects it in Shift+S ->
Scripts -> Run and it writes everything PERISCOPE can see about the open design
to a JSON file, plus a viewport PNG, plus an API-surface probe report.

It shares the exact extractor module the add-in uses, so what it dumps is what
the MCP tools would return. When the bridge misbehaves, running this answers
"is it the extractor or the plumbing?" in one click.

Output (override with the PERISCOPE_DUMP_DIR environment variable):
    %USERPROFILE%\\periscope_dump.json
    %USERPROFILE%\\periscope_dump.png
    %USERPROFILE%\\periscope_probe.json

Standard library only.
"""

import json
import os
import sys
import time
import traceback

import adsk.core
import adsk.fusion

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)


def run(context):
    app = adsk.core.Application.get()
    ui = app.userInterface if app else None
    started = time.time()
    out_dir = _output_dir()
    written = []
    problems = []

    try:
        os.makedirs(out_dir, exist_ok=True)
    except OSError as exc:
        _tell(ui, "PERISCOPE dump could not create %s\n\n%s" % (out_dir, exc))
        return

    try:
        import periscope_extract as extract
    except Exception:
        _tell(ui, "PERISCOPE dump could not import the extractor.\n\n%s" % traceback.format_exc())
        return

    # 1. The probe runs first and independently: if the extractor is wrong about
    #    some API, the probe report is the thing that explains why the dump is
    #    thin, so it must not share the dump's fate.
    probe_path = os.path.join(out_dir, "periscope_probe.json")
    try:
        probe = extract.probe_api(app)
        probe["_meta"] = _meta(app, started)
        _write_json(probe_path, probe)
        written.append(probe_path)
    except Exception:
        problems.append("probe: " + traceback.format_exc())

    # 2. The full dump. Each section is attempted separately so one bad section
    #    cannot cost us the rest.
    dump = {"_meta": _meta(app, started), "sections": {}}
    design, note = extract.resolve_design(app, None)
    dump["_meta"]["design_resolution"] = note

    sections = [
        ("session", lambda: extract.extract_session(app)),
        ("selection", lambda: extract.extract_selection(app)),
    ]
    if design is not None:
        sections.extend([
            ("tree", lambda: extract.extract_tree(design)),
            ("joints", lambda: extract.extract_joints(design)),
            ("rigid_groups", lambda: extract.extract_rigid_groups(design)),
            ("constraints", lambda: extract.extract_constraints(design)),
            ("timeline", lambda: extract.extract_timeline(design)),
            ("parameters", lambda: extract.extract_parameters(design)),
        ])

    for name, fn in sections:
        section_start = time.time()
        try:
            dump["sections"][name] = fn()
        except Exception:
            dump["sections"][name] = {"error": traceback.format_exc()}
            problems.append("%s: %s" % (name, traceback.format_exc(limit=1).strip()))
        dump["sections"].setdefault("_timing_ms", {})[name] = round(
            (time.time() - section_start) * 1000.0, 1
        )

    dump_path = os.path.join(out_dir, "periscope_dump.json")
    try:
        _write_json(dump_path, dump)
        written.append(dump_path)
    except Exception:
        problems.append("write dump: " + traceback.format_exc())

    # 3. Viewport PNG, written directly to disk rather than through base64.
    png_path = os.path.join(out_dir, "periscope_dump.png")
    try:
        result = extract.capture_viewport(app, path=png_path, embed=False)
        if result.get("saved"):
            written.append(png_path)
        else:
            problems.append("viewport: " + str(result.get("error", "not saved")))
    except Exception:
        problems.append("viewport: " + traceback.format_exc(limit=1).strip())

    elapsed = time.time() - started
    lines = ["PERISCOPE dump finished in %.1f s." % elapsed, ""]
    lines.extend("Wrote: " + p for p in written)
    if problems:
        lines.append("")
        lines.append("%d section(s) had problems (details are in the JSON):" % len(problems))
        lines.extend("  - " + p.splitlines()[-1][:160] for p in problems)
    _tell(ui, "\n".join(lines))


def stop(context):
    pass


def _output_dir():
    override = os.environ.get("PERISCOPE_DUMP_DIR")
    if override:
        return os.path.abspath(os.path.expanduser(override))
    return os.path.expanduser("~")


def _meta(app, started):
    meta = {
        "generated_by": "PeriscopeDump",
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "python_version": sys.version.replace("\n", " "),
        "executable": sys.executable,
    }
    try:
        meta["fusion_version"] = app.version
    except Exception:
        meta["fusion_version"] = None
    return meta


def _write_json(path, payload):
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, indent=2, ensure_ascii=False, default=str)


def _tell(ui, message):
    if ui is not None:
        try:
            ui.messageBox(message, "PERISCOPE")
            return
        except Exception:
            pass
    try:
        with open(os.path.join(_output_dir(), "periscope_dump_message.txt"), "w",
                  encoding="utf-8") as fh:
            fh.write(message)
    except Exception:
        pass
