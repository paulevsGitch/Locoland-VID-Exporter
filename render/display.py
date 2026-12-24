# SPDX-License-Identifier: MIT
from __future__ import annotations

import os
import time


def visual_render_enabled(context) -> bool:
    try:
        settings = getattr(context.scene, "locoland_vid_export", None)
        if settings is None:
            return False
        return bool(getattr(settings, "visual_render_window", True))
    except Exception:
        return False


def _enum_has(obj, prop_name: str, value: str) -> bool:
    try:
        prop = obj.bl_rna.properties[prop_name]
        return value in {item.identifier for item in prop.enum_items}
    except Exception:
        return False


def _redraw(context, iterations: int = 1) -> None:
    try:
        screen = getattr(context, "screen", None)
        if screen is not None:
            for area in screen.areas:
                area.tag_redraw()
    except Exception:
        pass
    try:
        import bpy
        bpy.ops.wm.redraw_timer(type="DRAW_WIN_SWAP", iterations=max(1, int(iterations)))
    except Exception:
        pass


def begin_visual_render(context, label: str = "Render"):
    """Prepare Blender Render Window / Render View for a render call.

    This helper only changes the temporary render display destination.  It does
    not change render engine, CPU/GPU device, material nodes, color management,
    writer, ZBuffer or Mesh-Z logic.

    Returns the previous display_mode value, or None if nothing was changed.
    """
    if not visual_render_enabled(context):
        return None
    import bpy
    scene = context.scene
    old_mode = None
    try:
        old_mode = scene.render.display_mode
    except Exception:
        old_mode = None
    try:
        preferred = None
        for mode in ("WINDOW", "SCREEN", "AREA"):
            if _enum_has(scene.render, "display_mode", mode):
                preferred = mode
                break
        if preferred is not None:
            scene.render.display_mode = preferred
    except Exception:
        pass
    try:
        settings = getattr(scene, "locoland_vid_export", None)
        if settings is not None:
            settings.export_progress_note = f"Rendering: {label}"[:256]
            settings.last_status = f"Rendering: {label}"[:256]
    except Exception:
        pass
    try:
        bpy.ops.render.view_show("INVOKE_DEFAULT")
    except Exception:
        try:
            bpy.ops.render.view_show()
        except Exception:
            pass
    _redraw(context, 2)
    return old_mode


def restore_render_display(context, old_mode) -> None:
    if old_mode is None:
        return
    try:
        context.scene.render.display_mode = old_mode
    except Exception:
        pass


def _set_progress_note(context, text: str) -> None:
    try:
        settings = getattr(context.scene, "locoland_vid_export", None)
        if settings is not None:
            settings.export_progress_note = str(text)[:256]
            settings.last_status = str(text)[:256]
    except Exception:
        pass


def _render_complete_flag():
    return {"done": False, "cancelled": False, "started": False}


def render_with_ui_feedback(context, *, write_still: bool, label: str, expected_path: str | None = None, timeout: float = 24 * 60 * 60) -> None:
    """Run Blender render with redraw feedback around INVOKE_DEFAULT.

    `bpy.ops.render.render("EXEC_DEFAULT")` blocks Python until the render is
    done.  On Blender 5.x that can make the main window look frozen and the
    Render Window may only repaint at the first/last frame.  This wrapper uses
    Blender's invoked render path plus render handlers, then keeps a small
    redraw/poll loop alive until Blender reports the render as complete.  It
    intentionally does not treat an existing output file as completion because
    PNG files may exist before all compressed IDAT data is flushed.  If
    INVOKE_DEFAULT is not available in the current context, it falls back to
    EXEC_DEFAULT rather than changing renderer/device settings.
    """
    import bpy

    if not visual_render_enabled(context):
        result = bpy.ops.render.render("EXEC_DEFAULT", write_still=write_still)
        if "CANCELLED" in result:
            raise RuntimeError(f"Render cancelled: {label}")
        return

    state = _render_complete_flag()

    def _on_init(scene, *args):
        state["started"] = True
        _set_progress_note(context, f"Rendering: {label}")

    def _on_complete(scene, *args):
        state["done"] = True
        _set_progress_note(context, f"Render finished: {label}")

    def _on_cancel(scene, *args):
        state["done"] = True
        state["cancelled"] = True
        _set_progress_note(context, f"Render cancelled: {label}")

    added = []
    try:
        for collection, fn in (
            (bpy.app.handlers.render_init, _on_init),
            (bpy.app.handlers.render_complete, _on_complete),
            (bpy.app.handlers.render_cancel, _on_cancel),
        ):
            try:
                collection.append(fn)
                added.append((collection, fn))
            except Exception:
                pass

        start = time.monotonic()
        try:
            result = bpy.ops.render.render("INVOKE_DEFAULT", write_still=write_still)
        except Exception:
            # Some contexts refuse INVOKE_DEFAULT.  Use the original stable path.
            result = bpy.ops.render.render("EXEC_DEFAULT", write_still=write_still)
            if "CANCELLED" in result:
                raise RuntimeError(f"Render cancelled: {label}")
            return

        if "CANCELLED" in result:
            raise RuntimeError(f"Render cancelled: {label}")

        # If the invoked operator completed synchronously, the handlers may have
        # already fired.  Otherwise keep the UI drawing until Blender reports the
        # render as complete.  The loop does not process exporter buttons and is
        # intentionally small; it is only to keep Blender's own render display and
        # OS window alive during the render job.
        last_note = 0.0
        while True:
            if state["cancelled"]:
                raise RuntimeError(f"Render cancelled: {label}")
            # Wait for Blender's render-complete handler instead of assuming
            # the result buffer is ready when the operator first returns.
            if state["done"]:
                break
            now = time.monotonic()
            if timeout and (now - start) > timeout:
                raise RuntimeError(f"Render timeout: {label}")
            if now - last_note > 0.5:
                _set_progress_note(context, f"Rendering: {label} ({int(now - start)}s)")
                last_note = now
            _redraw(context, 1)
            time.sleep(0.05)
        _redraw(context, 2)
    finally:
        for collection, fn in reversed(added):
            try:
                collection.remove(fn)
            except Exception:
                pass
