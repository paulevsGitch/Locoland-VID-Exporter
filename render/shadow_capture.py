# SPDX-License-Identifier: MIT
"""Render a selected shadowcaster object into an isolated Position pass."""
from __future__ import annotations


def _visible_alpha(rgba, threshold=8) -> bool:
    return any(int(rgba[offset]) > threshold for offset in range(3, len(rgba), 4))


def _object_tree(root):
    """Return an object and all descendants, preserving deterministic order."""
    result = []
    seen = set()
    pending = [root]
    while pending:
        obj = pending.pop(0)
        key = getattr(obj, "name", None)
        if key in seen:
            continue
        seen.add(key)
        result.append(obj)
        pending.extend(list(getattr(obj, "children", ())))
    return result


def capture_shadowcaster_buffers(
    context, shadowcaster, *, temp_dir=None, token="shadowcaster", alpha_threshold=8
):
    """Render only the selected shadowcaster object tree and return RGBA/Position buffers."""
    from .capture import render_current_rgba
    from .depth_capture import (
        begin_position_pass_capture,
        cancel_position_pass_capture,
        finish_position_pass_capture,
    )

    if shadowcaster is None:
        return 0, 0, b"", b"", []
    if getattr(shadowcaster, "type", "") in {"CAMERA", "LIGHT"}:
        raise ValueError("Shadowcaster must be a renderable geometry object")

    scene = context.scene
    if scene.objects.get(getattr(shadowcaster, "name", "")) is None:
        raise ValueError("Shadowcaster must be linked to the active scene")

    target_names = {obj.name for obj in _object_tree(shadowcaster)}
    original_states = [(obj, bool(obj.hide_render)) for obj in scene.objects]
    position_session = None
    try:
        for obj, _was_hidden in original_states:
            obj_type = getattr(obj, "type", "")
            if obj_type in {"CAMERA", "LIGHT"}:
                continue
            if getattr(obj, "name", None) in target_names:
                obj.hide_render = False
            else:
                obj.hide_render = True
        context.view_layer.update()

        position_session = begin_position_pass_capture(
            context, temp_dir=temp_dir, token=f"shadow_{token}"
        )
        width, height, rgba = render_current_rgba(
            context,
            do_render=True,
            unpremultiply=False,
            external_exr_dir=position_session.get("tmpdir"),
            external_exr_prefix=position_session.get("color_prefix"),
            temp_dir=temp_dir,
            temp_prefix=f"shadowcaster_{token}",
        )
        if not _visible_alpha(rgba, threshold=int(alpha_threshold)):
            cancel_position_pass_capture(position_session)
            position_session = None
            return width, height, rgba, bytes(width * height * 2), []

        z_result = finish_position_pass_capture(context, position_session, rgba)
        position_session = None
        if z_result.shadow_z_words is None:
            raise RuntimeError("Shadowcaster did not produce validated Position data for shadow points")
        return width, height, rgba, z_result.shadow_z_words, list(z_result.warnings)
    finally:
        if position_session is not None:
            cancel_position_pass_capture(position_session)
        for obj, was_hidden in original_states:
            try:
                obj.hide_render = was_hidden
            except ReferenceError:
                pass
        try:
            context.view_layer.update()
        except Exception:
            pass


def capture_shadowcaster_points(context, shadowcaster, *, temp_dir=None, token="shadowcaster"):
    """Compatibility wrapper returning Alpha-Based points from validated samples."""
    from ..vid.shadow_points import build_shadow_points

    width, height, rgba, shadow_z_words, _warnings = capture_shadowcaster_buffers(
        context, shadowcaster, temp_dir=temp_dir, token=token
    )
    if width <= 0 or height <= 0 or not _visible_alpha(rgba):
        return []
    return build_shadow_points(width, height, rgba, shadow_z_words)
