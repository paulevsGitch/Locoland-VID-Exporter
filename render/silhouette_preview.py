# SPDX-License-Identifier: MIT
"""Viewport-only ground-shadow preview helpers."""
from __future__ import annotations

import math


PREVIEW_OBJECT_NAME = "Locoland VID Shadow Preview"
_PREVIEW_TAG = "locoland_vid_shadow_preview"
_PREVIEW_FRAME_TAG = "locoland_vid_shadow_preview_frame"
_PREVIEW_MODE_TAG = "locoland_vid_shadow_preview_mode"
_PREVIEW_COLOR = (1.0, 0.035, 0.78, 1.0)


def find_shadow_preview(scene):
    """Return the preview object linked to *scene*, if one exists."""
    if scene is None:
        return None
    for obj in getattr(scene, "objects", ()):
        try:
            if bool(obj.get(_PREVIEW_TAG, False)):
                return obj
        except Exception:
            if getattr(obj, "name", None) == PREVIEW_OBJECT_NAME:
                return obj
    return None


def has_shadow_preview(scene) -> bool:
    return find_shadow_preview(scene) is not None


def remove_shadow_preview(scene) -> bool:
    """Remove the viewport preview and its orphaned curve/material datablocks."""
    import bpy

    obj = find_shadow_preview(scene)
    if obj is None:
        return False
    curve_data = getattr(obj, "data", None)
    materials = list(getattr(curve_data, "materials", ())) if curve_data else []
    try:
        bpy.data.objects.remove(obj, do_unlink=True)
    except (ReferenceError, RuntimeError):
        return False
    if curve_data is not None:
        try:
            if curve_data.users == 0:
                bpy.data.curves.remove(curve_data)
        except (ReferenceError, RuntimeError):
            pass
    for material in materials:
        try:
            if material.users == 0:
                bpy.data.materials.remove(material)
        except (ReferenceError, RuntimeError):
            pass
    return True


def create_shadow_preview(context, world_loops, line_radius: float, *, mode: str = "SILHOUETTE") -> object:
    """Create a bright, one-render-pixel-wide curve visible only in the viewport."""
    import bpy

    scene = context.scene
    normalized_loops = []
    for loop in world_loops or ():
        points = []
        for point in loop:
            try:
                x, y, z = (float(component) for component in point)
            except (TypeError, ValueError, OverflowError):
                continue
            if not all(math.isfinite(value) for value in (x, y, z)):
                continue
            points.append((x, y, z))
        if len(points) >= 3:
            normalized_loops.append(points)
    if not normalized_loops:
        raise RuntimeError("The shadow render did not produce any preview contours")

    remove_shadow_preview(scene)

    curve = bpy.data.curves.new(PREVIEW_OBJECT_NAME, type="CURVE")
    curve.dimensions = "3D"
    curve.resolution_u = 1
    curve.bevel_resolution = 0
    curve.bevel_depth = max(1.0e-5, float(line_radius))
    curve.fill_mode = "FULL"

    for loop in normalized_loops:
        spline = curve.splines.new(type="POLY")
        spline.points.add(len(loop) - 1)
        for point, coordinate in zip(spline.points, loop):
            point.co = (coordinate[0], coordinate[1], coordinate[2], 1.0)
        spline.use_cyclic_u = True

    obj = bpy.data.objects.new(PREVIEW_OBJECT_NAME, curve)
    scene.collection.objects.link(obj)
    obj.hide_render = True
    obj.show_in_front = True
    obj.display_type = "SOLID"
    obj.color = _PREVIEW_COLOR
    obj[_PREVIEW_TAG] = True
    obj[_PREVIEW_FRAME_TAG] = int(scene.frame_current)
    obj[_PREVIEW_MODE_TAG] = str(mode or "").upper()

    material = bpy.data.materials.new(PREVIEW_OBJECT_NAME + " Material")
    material.diffuse_color = _PREVIEW_COLOR
    material.use_nodes = True
    nodes = material.node_tree.nodes
    nodes.clear()
    emission = nodes.new("ShaderNodeEmission")
    emission.inputs["Color"].default_value = _PREVIEW_COLOR
    emission.inputs["Strength"].default_value = 2.0
    output = nodes.new("ShaderNodeOutputMaterial")
    material.node_tree.links.new(emission.outputs["Emission"], output.inputs["Surface"])
    curve.materials.append(material)

    return obj



def vid_shadow_point_to_ground_pixel(point):
    """Convert a stored VID point with OpenLocoland's exact ground projection."""
    from ..vid.shadow_points import project_vid_point_to_ground

    return project_vid_point_to_ground(point)


def vid_shadow_points_to_world_loop(context, points, width: int, height: int):
    """Project final VID shadow points onto the world ground plane for preview.

    VID points are stored as ``(x, row + z, z)``.  The game projects them to
    ground pixels using ``(x + 0.35*z, y - 0.7*z)``.  This helper applies that
    exact projection first, then maps the resulting pixel through the active
    export camera onto world Z=0.  Using the camera frame (rather than an axis-
    aligned screen approximation) keeps previews aligned in legacy scenes
    with camera yaw, shift, and older rig transforms.
    """
    from .silhouette_capture import _ground_ray_for_pixel

    scene = context.scene
    camera = getattr(scene, "camera", None)
    width, height = int(width), int(height)
    if camera is None or width <= 0 or height <= 0:
        raise RuntimeError("A valid export camera and render size are required for shadow preview")

    loop = []
    for point in points or ():
        try:
            x, y, z = (float(component) for component in point)
        except (TypeError, ValueError, OverflowError):
            continue
        if not all(math.isfinite(value) for value in (x, y, z)):
            continue

        ground_x, ground_row = vid_shadow_point_to_ground_pixel((x, y, z))
        ground_point = _ground_ray_for_pixel(scene, camera, ground_x, ground_row, width, height)
        if ground_point is None:
            continue
        loop.append((float(ground_point.x), float(ground_point.y), 0.003))

    if len(loop) < 3:
        raise RuntimeError(
            "The generated VID shadow points could not be projected onto the ground for preview"
        )

    cx = max(0.0, min(float(width - 1), width * 0.5))
    cy = max(0.0, min(float(height - 1), height * 0.5))
    center = _ground_ray_for_pixel(scene, camera, cx, cy, width, height)
    neighbours = []
    if center is not None and cx + 1.0 < width:
        adjacent = _ground_ray_for_pixel(scene, camera, cx + 1.0, cy, width, height)
        if adjacent is not None:
            neighbours.append(float((adjacent - center).length))
    if center is not None and cy + 1.0 < height:
        adjacent = _ground_ray_for_pixel(scene, camera, cx, cy + 1.0, width, height)
        if adjacent is not None:
            neighbours.append(float((adjacent - center).length))
    line_radius = max(1.0e-5, min(neighbours) * 0.5) if neighbours else 0.001
    return loop, line_radius

def register_frame_change_handler():
    """Hide a preview when the timeline leaves the frame it was built for."""
    import bpy
    from bpy.app.handlers import persistent

    handler = getattr(register_frame_change_handler, "_handler", None)
    if handler is None:
        @persistent
        def _handler(scene, *_args):
            try:
                obj = find_shadow_preview(scene)
                if obj is not None:
                    settings = getattr(scene, "locoland_vid_export", None)
                    mode = str(getattr(settings, "shadow_mode", "NONE")) if settings is not None else "NONE"
                    preview_mode = str(obj.get(_PREVIEW_MODE_TAG, "SILHOUETTE"))
                    if (mode == "NONE" or mode != preview_mode
                            or int(obj.get(_PREVIEW_FRAME_TAG, -1)) != int(scene.frame_current)):
                        remove_shadow_preview(scene)
            except Exception:
                pass
        register_frame_change_handler._handler = _handler
        handler = _handler
    handlers = bpy.app.handlers.frame_change_post
    if handler not in handlers:
        handlers.append(handler)


def unregister_frame_change_handler():
    try:
        import bpy
        handler = getattr(register_frame_change_handler, "_handler", None)
        if handler is not None and handler in bpy.app.handlers.frame_change_post:
            bpy.app.handlers.frame_change_post.remove(handler)
    except Exception:
        pass
