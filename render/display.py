# SPDX-License-Identifier: MIT
from __future__ import annotations

import time


def visual_render_enabled(context) -> bool:
    """Return whether the user explicitly wants Blender's render window shown."""
    try:
        settings = getattr(context.scene, "locoland_vid_export", None)
        if settings is None:
            return False
        if hasattr(settings, "hide_render_window"):
            return not bool(settings.hide_render_window)
        # Compatibility with scenes saved before v1.2.0.
        return bool(getattr(settings, "visual_render_window", False))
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


def _read_render_display_state(context) -> dict:
    """Snapshot both scene and user-preference render display settings.

    Blender 5.x uses PreferencesView.render_display_type to decide whether an
    invoked render opens a separate window.  Scene.render.display_mode is also
    saved/restored for compatibility with versions and contexts that still use
    it directly.
    """
    state = {
        "scene_display_mode": None,
        "preferences_render_display_type": None,
    }
    try:
        render = context.scene.render
        if hasattr(render, "display_mode"):
            state["scene_display_mode"] = str(render.display_mode)
    except Exception:
        pass
    try:
        view = context.preferences.view
        if hasattr(view, "render_display_type"):
            state["preferences_render_display_type"] = str(view.render_display_type)
    except Exception:
        pass
    return state


def _set_render_display_mode(context, mode: str) -> None:
    """Set all available Blender render display controls to the same mode."""
    try:
        render = context.scene.render
        if hasattr(render, "display_mode"):
            render.display_mode = mode
    except Exception:
        pass
    try:
        view = context.preferences.view
        if hasattr(view, "render_display_type"):
            view.render_display_type = mode
    except Exception:
        pass


def begin_visual_render(context, label: str = "Render"):
    """Prepare Blender's render display before an invoked render.

    In Blender 5.x ``preferences.view.render_display_type`` is the decisive
    setting for opening a render window.  The old implementation only changed
    ``scene.render.display_mode``; INVOKE_DEFAULT continued to use the user's
    global WINDOW preference and opened a separate window anyway.

    Both values are changed temporarily and returned as a snapshot so callers
    can restore the user's exact settings after each frame, including on error
    or cancellation.
    """
    import bpy

    old_state = _read_render_display_state(context)
    try:
        if visual_render_enabled(context):
            preferred = "WINDOW"
            # Keep the legacy scene setting in sync when it supports WINDOW.
            _set_render_display_mode(context, preferred)
        else:
            # NONE means Keep User Interface: no separate Render Window.
            _set_render_display_mode(context, "NONE")
    except Exception as exc:
        try:
            from ..diagnostics import log_script_exception
            log_script_exception("Render display mode setup", exc)
        except Exception:
            print(f"[Locoland VID Exporter] Failed to set render display mode: {exc}", flush=True)

    try:
        settings = getattr(context.scene, "locoland_vid_export", None)
        if settings is not None:
            settings.export_progress_note = f"Rendering: {label}"[:256]
            settings.last_status = f"Rendering: {label}"[:256]
    except Exception:
        pass

    if visual_render_enabled(context):
        try:
            bpy.ops.render.view_show("INVOKE_DEFAULT")
        except Exception:
            try:
                bpy.ops.render.view_show()
            except Exception:
                pass
    _redraw(context, 2)
    return old_state


def restore_render_display(context, old_state) -> None:
    """Restore the scene and global render-display preferences exactly."""
    if old_state is None:
        return

    # Accept the previous v1.2.0 string token for defensive compatibility.
    if isinstance(old_state, str):
        try:
            context.scene.render.display_mode = old_state
        except Exception:
            pass
        return

    if not isinstance(old_state, dict):
        return

    scene_mode = old_state.get("scene_display_mode")
    if scene_mode is not None:
        try:
            context.scene.render.display_mode = scene_mode
        except Exception:
            pass

    preference_mode = old_state.get("preferences_render_display_type")
    if preference_mode is not None:
        try:
            context.preferences.view.render_display_type = preference_mode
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
