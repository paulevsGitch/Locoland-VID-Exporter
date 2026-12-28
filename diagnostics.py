# SPDX-License-Identifier: MIT
"""Console diagnostics for script-side Locoland VID Exporter errors."""
from __future__ import annotations

import datetime
import sys
import traceback


def log_script_exception(operation: str, exception: BaseException, settings=None) -> str:
    """Print the complete exception and traceback to Blender's system console.

    Blender's operator reports are intentionally short. This companion logger
    writes the full traceback, operation name and Blender/Python versions so a
    user can provide an actionable bug report without enabling a debugger.
    """
    trace = traceback.format_exc()
    if not trace or trace.strip() == "NoneType: None":
        trace = "".join(traceback.format_exception(type(exception), exception, exception.__traceback__))
    try:
        import bpy
        blender_version = ".".join(str(part) for part in bpy.app.version)
    except Exception:
        blender_version = "unknown"

    stamp = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
    report = (
        "\n"
        "=" * 78 + "\n"
        f"[Locoland VID Exporter] SCRIPT ERROR: {operation}\n"
        f"Time: {stamp}\n"
        f"Blender: {blender_version}\n"
        f"Python: {sys.version.split()[0]}\n"
        f"Exception: {type(exception).__name__}: {exception}\n"
        "Traceback:\n"
        f"{trace.rstrip()}\n"
        "=" * 78 + "\n"
    )
    try:
        sys.stderr.write(report)
        sys.stderr.flush()
    except Exception:
        try:
            print(report, flush=True)
        except Exception:
            pass

    if settings is not None:
        try:
            old = str(getattr(settings, "render_log", "") or "")
            addition = f"\n[{stamp}] ERROR {operation}: {type(exception).__name__}: {exception}\n{trace}"
            settings.render_log = (old + addition)[-7900:]
        except Exception:
            pass
    return report
