# SPDX-License-Identifier: MIT
"""Geometry selection and camera-bound helpers for Locoland VID-Z capture."""
from __future__ import annotations

def _iter_check_objects(context):
    """Return renderable mesh-like objects selected by the Locoland export scope."""
    try:
        from ..scene_setup import object_core_objects
        objects = object_core_objects(context)
    except Exception:
        objects = []
    return [
        obj for obj in objects
        if getattr(obj, "type", None) in {"MESH", "CURVE", "SURFACE", "FONT", "META"}
    ]



def _camera_depth_range(context, objects) -> tuple[float, float]:
    """Estimate camera-space bounds for mapping per-pixel Z words."""
    from mathutils import Vector

    camera = context.scene.camera
    if camera is None:
        raise RuntimeError("No active camera for VID-Z capture")
    inverse = camera.matrix_world.inverted()
    depths = []
    for obj in objects:
        if not hasattr(obj, "bound_box"):
            continue
        for corner in obj.bound_box:
            point = inverse @ (obj.matrix_world @ Vector(corner))
            distance = max(0.0, -float(point.z))
            if distance > 0.0:
                depths.append(distance)
    if not depths:
        return 0.1, 100.0
    near, far = min(depths), max(depths)
    if far <= near + 1e-6:
        far = near + 1.0
    margin = (far - near) * 0.05
    return max(0.0, near - margin), far + margin

