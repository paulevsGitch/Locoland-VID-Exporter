# SPDX-License-Identifier: MIT
from __future__ import annotations

import time


def _tag_redraw(context) -> None:
    try:
        screen = getattr(context, "screen", None)
        if screen is not None:
            for area in screen.areas:
                area.tag_redraw()
    except Exception:
        pass


def _set_wait_cursor(context, wait: bool) -> None:
    try:
        window = getattr(context, "window", None)
        if window is not None:
            window.cursor_set("WAIT" if wait else "DEFAULT")
    except Exception:
        pass


def begin_task(context, settings, label: str, total: int = 1, note: str = "") -> None:
    total = max(1, int(total or 1))
    try:
        settings.export_busy = True
        settings.export_progress_label = str(label or "Export")[:128]
        settings.export_progress_total = total
        settings.export_progress_current = 0
        settings.export_progress_percent = 0
        settings.export_progress_note = str(note or "Preparing export")[:256]
        settings.export_progress_started_at = time.strftime("%H:%M:%S")
        settings.export_progress_started_ts = time.time()
        settings.export_progress_elapsed = 0.0
        settings.last_status = f"Export in progress: {settings.export_progress_label}"
    except Exception:
        pass
    try:
        context.window_manager.progress_begin(0, total)
    except Exception:
        pass
    _set_wait_cursor(context, True)
    _tag_redraw(context)


def update_task(context, settings, current: int, total: int | None = None, note: str = "") -> None:
    try:
        if total is None:
            total = int(getattr(settings, "export_progress_total", 1) or 1)
        total = max(1, int(total or 1))
        current = max(0, min(int(current or 0), total))
        percent = int(round((current / total) * 100.0))
        settings.export_busy = True
        settings.export_progress_total = total
        settings.export_progress_current = current
        settings.export_progress_percent = percent
        try:
            start_ts = float(getattr(settings, "export_progress_started_ts", 0.0) or 0.0)
            if start_ts > 0.0:
                settings.export_progress_elapsed = max(0.0, time.time() - start_ts)
        except Exception:
            pass
        if note:
            settings.export_progress_note = str(note)[:256]
        label = str(getattr(settings, "export_progress_label", "Export") or "Export")
        settings.last_status = f"Export in progress: {label} ({current}/{total})"
    except Exception:
        pass
    try:
        context.window_manager.progress_update(int(current or 0))
    except Exception:
        pass
    _tag_redraw(context)
    # Blender redraws are not fully asynchronous while bpy.ops.render.render is running.
    # This call still helps the sidebar/status bar catch up between frames on 5.x.
    try:
        import bpy
        bpy.ops.wm.redraw_timer(type="DRAW_WIN_SWAP", iterations=1)
    except Exception:
        pass


def _reset_completed_progress(settings):
    """Reset a completed 100% bar shortly after showing the finished state."""
    try:
        if bool(getattr(settings, "export_busy", False)):
            return None
        if int(getattr(settings, "export_progress_percent", 0) or 0) == 100:
            settings.export_progress_percent = 0
            settings.export_progress_current = 0
            settings.export_progress_total = 0
            try:
                import bpy
                for screen in bpy.data.screens:
                    for area in screen.areas:
                        area.tag_redraw()
            except Exception:
                pass
    except Exception:
        pass
    return None


def end_task(context, settings, *, success: bool = True, note: str = "") -> None:
    try:
        start_ts = float(getattr(settings, "export_progress_started_ts", 0.0) or 0.0)
        if start_ts > 0.0:
            settings.export_progress_elapsed = max(0.0, time.time() - start_ts)
    except Exception:
        pass
    try:
        settings.export_busy = False
        if success:
            settings.export_progress_percent = 100
            settings.export_progress_note = str(note or "Finished")[:256]
            settings.last_status = str(note or "Export finished")[:256]
        else:
            settings.export_progress_percent = 0
            settings.export_progress_current = 0
            settings.export_progress_total = 0
            settings.export_progress_note = str(note or "Export failed")[:256]
            settings.last_status = str(note or "Export failed")[:256]
    except Exception:
        pass
    try:
        context.window_manager.progress_end()
    except Exception:
        pass
    _set_wait_cursor(context, False)
    _tag_redraw(context)
    if success:
        try:
            import bpy
            bpy.app.timers.register(
                lambda: _reset_completed_progress(settings),
                first_interval=0.8,
            )
        except Exception:
            # In unusual background/test contexts the app timer may be absent.
            _reset_completed_progress(settings)
