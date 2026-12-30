# SPDX-License-Identifier: MIT
"""Render a cast-shadow mask and resolve its outline to source-surface points."""
from __future__ import annotations

import math

from ..vid.constants import alpha_threshold_for_settings, alpha_threshold_pass_value
from ..vid.silhouette import (
    SILHOUETTE_SAMPLE_STEP,
    build_silhouette_points,
    sample_silhouette_boundary_pixels,
    trace_silhouette_mask_loops,
)


SILHOUETTE_SUN_ANGLE = math.radians(2.0)


def _camera_frame_bounds(scene, camera):
    """Return the camera-local frame bounds for the current render aspect."""
    frame = camera.data.view_frame(scene=scene)
    min_x = min(float(point.x) for point in frame)
    max_x = max(float(point.x) for point in frame)
    min_y = min(float(point.y) for point in frame)
    max_y = max(float(point.y) for point in frame)
    if max_x - min_x <= 1.0e-9 or max_y - min_y <= 1.0e-9:
        raise RuntimeError("The camera has an invalid render frame")
    return min_x, max_x, min_y, max_y


def _remap_camera_coordinate_to_output(
    coordinate, base_frame, shadow_frame, output_width, output_height
):
    """Map a wide shadow-pass camera coordinate into the original VID frame."""
    base_min_x, base_max_x, base_min_y, base_max_y = base_frame
    shadow_min_x, shadow_max_x, shadow_min_y, shadow_max_y = shadow_frame
    local_x = shadow_min_x + float(coordinate.x) * (shadow_max_x - shadow_min_x)
    local_y = shadow_min_y + float(coordinate.y) * (shadow_max_y - shadow_min_y)
    normalized_x = (local_x - base_min_x) / (base_max_x - base_min_x)
    normalized_y = (local_y - base_min_y) / (base_max_y - base_min_y)
    screen_x = int(round(normalized_x * int(output_width)))
    source_row = int(round((1.0 - normalized_y) * int(output_height)))
    return screen_x, source_row


def _object_tree(root):
    result = []
    seen = set()
    pending = [root]
    while pending:
        obj = pending.pop(0)
        try:
            key = int(obj.as_pointer())
        except Exception:
            key = id(obj)
        if key in seen:
            continue
        seen.add(key)
        result.append(obj)
        try:
            pending.extend(list(obj.children))
        except (ReferenceError, AttributeError):
            pass
    return result


def _ground_ray_for_pixel(scene, camera, x, y, width, height):
    """Return the camera ray's intersection with world Z=0 for one pixel."""
    from mathutils import Vector

    frame = camera.data.view_frame(scene=scene)
    min_x = min(float(point.x) for point in frame)
    max_x = max(float(point.x) for point in frame)
    min_y = min(float(point.y) for point in frame)
    max_y = max(float(point.y) for point in frame)
    frame_z = sum(float(point.z) for point in frame) / len(frame)
    u = (float(x) + 0.5) / float(width)
    v = 1.0 - (float(y) + 0.5) / float(height)
    local_point = Vector((min_x + (max_x - min_x) * u,
                          min_y + (max_y - min_y) * v,
                          frame_z))
    matrix = camera.matrix_world
    if str(getattr(camera.data, "type", "ORTHO")) == "ORTHO":
        origin = matrix @ local_point
        direction = (matrix.to_3x3() @ Vector((0.0, 0.0, -1.0))).normalized()
    else:
        origin = matrix.translation.copy()
        direction = (matrix @ local_point - origin).normalized()
    if abs(float(direction.z)) <= 1.0e-9:
        return None
    distance = -float(origin.z) / float(direction.z)
    if distance <= 0.0 or not math.isfinite(distance):
        return None
    return origin + direction * distance


def _make_ground_plane(bpy, scene, center, size):
    mesh = bpy.data.meshes.new("LocolandVID_TEMP_Silhouette_Ground_Mesh")
    half = float(size) * 0.5
    z = 0.0
    mesh.from_pydata(
        ((center.x - half, center.y - half, z),
         (center.x + half, center.y - half, z),
         (center.x + half, center.y + half, z),
         (center.x - half, center.y + half, z)),
        (),
        ((0, 1, 2, 3),),
    )
    mesh.update()
    obj = bpy.data.objects.new("LocolandVID_TEMP_Silhouette_Ground", mesh)
    scene.collection.objects.link(obj)

    material = bpy.data.materials.new("LocolandVID_TEMP_Silhouette_White")
    material.use_nodes = True
    nodes = material.node_tree.nodes
    nodes.clear()
    diffuse = nodes.new("ShaderNodeBsdfDiffuse")
    diffuse.inputs["Color"].default_value = (1.0, 1.0, 1.0, 1.0)
    diffuse.inputs["Roughness"].default_value = 1.0
    output = nodes.new("ShaderNodeOutputMaterial")
    material.node_tree.links.new(diffuse.outputs["BSDF"], output.inputs["Surface"])
    obj.data.materials.append(material)
    return obj, mesh, material


def _make_black_world(bpy):
    world = bpy.data.worlds.new("LocolandVID_TEMP_Silhouette_World")
    world.use_nodes = True
    nodes = world.node_tree.nodes
    nodes.clear()
    background = nodes.new("ShaderNodeBackground")
    background.inputs["Color"].default_value = (0.0, 0.0, 0.0, 1.0)
    background.inputs["Strength"].default_value = 0.0
    output = nodes.new("ShaderNodeOutputWorld")
    world.node_tree.links.new(background.outputs["Background"], output.inputs["Surface"])
    return world


def _sun_light_vector(sun):
    from mathutils import Vector

    # A Blender Sun emits along its local -Z axis; trace back toward the source.
    matrix = sun.matrix_world
    direction = (matrix.to_3x3() @ Vector((0.0, 0.0, 1.0))).normalized()
    if float(direction.z) <= 0.0:
        raise RuntimeError("The selected Silhouette Sun must point down toward the ground plane")
    return direction


def _make_temporary_silhouette_sun(bpy, scene):
    """Duplicate the working Locoland Sun transform with independent shadow data."""
    standard_sun = _find_standard_sun(scene)
    if standard_sun is None:
        raise RuntimeError(
            "Silhouette shadow capture requires the standard 'Locoland Sun'. Run Setup Scene first."
        )

    light_object = None
    light_data = None
    try:
        # Copying the configured Sun preserves its exact evaluated rig transform,
        # including its parent, parent inverse, constraints and local orientation.
        light_object = standard_sun.copy()
        light_data = standard_sun.data.copy()
        light_object.data = light_data
        light_object.parent = standard_sun.parent
        light_object.parent_type = standard_sun.parent_type
        light_object.parent_bone = standard_sun.parent_bone
        light_object.matrix_parent_inverse = standard_sun.matrix_parent_inverse.copy()
        light_object.matrix_basis = standard_sun.matrix_basis.copy()
        light_object.name = "LocolandVID_TEMP_Silhouette_Sun"
        light_data.name = "LocolandVID_TEMP_Silhouette_Sun"
        scene.collection.objects.link(light_object)

        # Keep the diffuse light untouched while allowing a small soft-shadow penumbra.
        light_data.energy = 5.0
        light_data.color = (1.0, 1.0, 1.0)
        light_data.angle = SILHOUETTE_SUN_ANGLE
        if hasattr(light_data, "use_shadow"):
            light_data.use_shadow = True
        light_object.hide_render = False
        # Keep it in the active view-layer dependency graph while resolving its
        # evaluated world matrix; it is removed immediately after this pass.
        light_object.hide_viewport = False
        return light_object, light_data
    except Exception:
        if light_object is not None:
            try:
                bpy.data.objects.remove(light_object, do_unlink=True)
            except Exception:
                pass
        if light_data is not None:
            try:
                if light_data.users == 0:
                    bpy.data.lights.remove(light_data)
            except Exception:
                pass
        raise

def _find_standard_sun(scene):
    """Return the exact Locoland Sun used by the diffuse render."""
    sun = scene.objects.get("Locoland Sun") if hasattr(scene.objects, "get") else None
    if (sun is not None
            and getattr(sun, "type", "") == "LIGHT"
            and getattr(getattr(sun, "data", None), "type", "") == "SUN"):
        return sun
    return None


def _make_shadow_mask(rgba, width, height):
    """Extract hard cast shadows as dark pixels on the isolated white ground."""
    count = int(width) * int(height)
    expected = count * 4
    if width <= 0 or height <= 0 or len(rgba) < expected:
        raise RuntimeError("Silhouette pass returned an invalid ground pixel buffer")

    luminance = [0] * count
    opaque_values = []
    for index in range(count):
        offset = index * 4
        alpha = int(rgba[offset + 3])
        if alpha <= 0:
            continue
        value = int(round(
            0.2126 * int(rgba[offset])
            + 0.7152 * int(rgba[offset + 1])
            + 0.0722 * int(rgba[offset + 2])
        ))
        luminance[index] = value
        opaque_values.append(value)

    if not opaque_values:
        raise RuntimeError("Silhouette pass produced no visible white ground pixels")

    # The pass has no World illumination or diffuse bounce, so the lit plane
    # should form a bright cluster and cast shadows a dark cluster. Derive a
    # conservative threshold from the upper luminance tail so this also works
    # when the active color management or Sun strength changes the white level.
    opaque_values.sort()
    lit_reference = opaque_values[min(
        len(opaque_values) - 1,
        max(0, int(round((len(opaque_values) - 1) * 0.95))),
    )]
    if lit_reference < 96:
        raise RuntimeError(
            f"Silhouette ground is not sufficiently illuminated (lit reference={lit_reference}); "
            "check the selected Sun and its Strength"
        )

    cutoff = max(24, min(160, int(round(lit_reference * 0.50))))
    mask = bytearray(
        1 if int(rgba[index * 4 + 3]) > 0 and luminance[index] < cutoff else 0
        for index in range(count)
    )
    shadow_pixels = sum(mask)
    if shadow_pixels == 0:
        raise RuntimeError(
            f"No dark cast-shadow pixels were found on the white ground (cutoff={cutoff}, "
            f"lit reference={lit_reference})"
        )
    if shadow_pixels >= int(count * 0.98):
        raise RuntimeError(
            "Almost the entire ground was classified as shadow; the white ground may not "
            "be receiving direct Sun illumination"
        )
    return mask, cutoff


def _snapshot_cycles_shadow_settings(scene):
    cycles = getattr(scene, "cycles", None)
    if cycles is None:
        return None, {}
    names = (
        "diffuse_bounces",
        "glossy_bounces",
        "transmission_bounces",
        "volume_bounces",
        "use_denoising",
    )
    saved = {}
    for name in names:
        if hasattr(cycles, name):
            try:
                saved[name] = getattr(cycles, name)
            except Exception:
                pass
    return cycles, saved


def _configure_cycles_shadow_pass(cycles):
    if cycles is None:
        return
    # Direct lighting still shades the ground, but secondary diffuse/reflective
    # paths cannot fill the hard shadow with bounced light. Denoising is disabled
    # because it can smear bright ground samples into small dark shadow regions.
    for name in ("diffuse_bounces", "glossy_bounces", "transmission_bounces", "volume_bounces"):
        if hasattr(cycles, name):
            try:
                setattr(cycles, name, 0)
            except Exception:
                pass
    if hasattr(cycles, "use_denoising"):
        try:
            cycles.use_denoising = False
        except Exception:
            pass


def _restore_cycles_shadow_settings(cycles, saved):
    if cycles is None:
        return
    for name, value in saved.items():
        try:
            setattr(cycles, name, value)
        except Exception:
            pass


def capture_silhouette_shadow_points(
    context,
    source_objects,
    *,
    temp_dir=None,
    token="silhouette",
    alpha_threshold=None,
    warning_callback=None,
    preview_callback=None,
    resolve_points=True,
):
    """Render source shadows on a white ground and vectorize them to VID points.

    Source objects are invisible to camera rays but remain visible to shadow rays.
    Their shadow-mask boundary is resolved against the evaluated scene using rays
    from the ground toward the Sun; the highest source surface hit supplies Z.
    """
    import bpy
    from bpy_extras.object_utils import world_to_camera_view

    scene = context.scene
    camera = scene.camera
    if camera is None:
        raise RuntimeError("Silhouette mode requires an active Locoland camera")
    if str(getattr(scene.render, "engine", "")) != "CYCLES":
        raise RuntimeError("Silhouette mode currently requires the Cycles render engine")

    from .capture import _expected_render_size
    output_width, output_height = _expected_render_size(scene)
    original_resolution_x = int(scene.render.resolution_x)
    original_ortho_scale = (
        float(camera.data.ortho_scale)
        if getattr(camera.data, "type", None) == "ORTHO"
        else None
    )
    base_camera_frame = _camera_frame_bounds(scene, camera)

    sources = []
    seen = set()
    for root in source_objects or ():
        for obj in _object_tree(root):
            try:
                key = int(obj.as_pointer())
            except Exception:
                key = id(obj)
            if key not in seen and getattr(obj, "type", "") not in {"CAMERA", "LIGHT"}:
                seen.add(key)
                sources.append(obj)
    if not sources:
        raise RuntimeError("Silhouette mode has no source geometry")

    sun = None
    temporary_sun_data = None
    light_direction = None

    if alpha_threshold is None:
        alpha_threshold = alpha_threshold_for_settings(
            getattr(scene, "locoland_vid_export", None)
        )
    alpha_threshold = max(0, min(255, int(alpha_threshold)))

    source_ids = set()
    for obj in sources:
        try:
            source_ids.add(int(obj.as_pointer()))
            original = getattr(obj, "original", None)
            if original is not None:
                source_ids.add(int(original.as_pointer()))
        except Exception:
            source_ids.add(id(obj))

    # Geometry Nodes object/collection instances may use source objects that
    # are not parented below the instancer. Discover those source IDs before
    # changing visibility so their ray-query visibility can be configured too.
    instance_source_ids = set()
    try:
        initial_depsgraph = context.evaluated_depsgraph_get()
        for instance in initial_depsgraph.object_instances:
            if not bool(getattr(instance, "is_instance", False)):
                continue
            parent = getattr(instance, "parent", None)
            parent_original = getattr(parent, "original", parent)
            try:
                parent_id = int(parent_original.as_pointer())
            except Exception:
                parent_id = id(parent_original)
            if parent_id not in source_ids:
                continue
            instance_object = getattr(instance, "object", None)
            if instance_object is None:
                continue
            instance_original = getattr(instance_object, "original", instance_object)
            try:
                instance_source_ids.add(int(instance_original.as_pointer()))
            except Exception:
                instance_source_ids.add(id(instance_original))
    except Exception:
        pass

    ray_source_ids = source_ids | instance_source_ids
    original_world = scene.world
    original_film_transparent = bool(scene.render.film_transparent)
    original_use_compositing = bool(scene.render.use_compositing)
    original_motion_blur = getattr(scene.render, "use_motion_blur", None)
    original_alpha_threshold = getattr(context.view_layer, "pass_alpha_threshold", None)
    object_states = []
    light_shadow_state = None
    light_angle_state = None
    cycles_settings, original_cycles_settings = _snapshot_cycles_shadow_settings(scene)
    view_layer = context.view_layer
    plane = plane_mesh = plane_material = temporary_world = None
    points = []
    preview_world_loops = []
    preview_line_radius = 0.001
    ray_stats = {"samples": 0, "direct_hits": 0, "neighbor_recovered": 0, "missed": 0}
    shadow_camera_frame = base_camera_frame
    width, height = output_width, output_height

    try:
        sun, temporary_sun_data = _make_temporary_silhouette_sun(bpy, scene)

        try:
            view_layer.update()
            depsgraph = context.evaluated_depsgraph_get()
            depsgraph.update()
            evaluated_sun = sun.evaluated_get(depsgraph)
        except Exception:
            evaluated_sun = sun
        light_direction = _sun_light_vector(evaluated_sun)
        light_shadow_state = getattr(sun.data, "use_shadow", None)
        light_angle_state = getattr(sun.data, "angle", None)
        # The independent light uses a two-degree angular size; the standard
        # diffuse Sun remains untouched throughout the shadow-only pass.
        if temporary_sun_data is not None:
            if hasattr(sun.data, "angle"):
                sun.data.angle = SILHOUETTE_SUN_ANGLE
            if hasattr(sun.data, "use_shadow"):
                sun.data.use_shadow = True
        _configure_cycles_shadow_pass(cycles_settings)

        # Widen only the temporary shadow pass. Keep the original vertical camera
        # framing by scaling an orthographic camera with the changed aspect ratio.
        scene.render.resolution_x = int(scene.render.resolution_y) * 2
        if original_ortho_scale is not None:
            unscaled_shadow_frame = _camera_frame_bounds(scene, camera)
            base_frame_height = base_camera_frame[3] - base_camera_frame[2]
            shadow_frame_height = unscaled_shadow_frame[3] - unscaled_shadow_frame[2]
            if shadow_frame_height > 1.0e-9:
                camera.data.ortho_scale = (
                    original_ortho_scale * base_frame_height / shadow_frame_height
                )
        try:
            view_layer.update()
            context.evaluated_depsgraph_get().update()
        except Exception:
            pass

        width, height = _expected_render_size(scene)
        shadow_camera_frame = _camera_frame_bounds(scene, camera)

        # Save and configure all scene objects. Only the source can cast shadows;
        # only the ground plane is visible to camera rays.
        for obj in scene.objects:
            try:
                state = {
                    "object": obj,
                    "hide_render": bool(obj.hide_render),
                    "visible_camera": getattr(obj, "visible_camera", None),
                    "visible_shadow": getattr(obj, "visible_shadow", None),
                    "visible_raycast": getattr(obj, "visible_raycast", None),
                }
                object_states.append(state)
                object_id = int(obj.as_pointer())
                is_source = object_id in source_ids
                is_instance_source = object_id in instance_source_ids
                is_ray_source = object_id in ray_source_ids
                is_camera = obj == camera
                is_sun = obj == sun
                if obj.type == "CAMERA":
                    obj.hide_render = not is_camera
                elif obj.type == "LIGHT":
                    obj.hide_render = not is_sun
                else:
                    # External Geometry Nodes instance sources are not children
                    # of the shadowcaster. They must remain in the render graph
                    # and cast shadows even though they are not direct sources.
                    obj.hide_render = not is_ray_source
                if hasattr(obj, "visible_camera"):
                    obj.visible_camera = False if is_ray_source else True
                if hasattr(obj, "visible_shadow"):
                    obj.visible_shadow = bool(is_ray_source)
                if hasattr(obj, "visible_raycast"):
                    # Scene.ray_cast uses the evaluated scene ray-query visibility.
                    # Keep the instancer and its external GN source objects queryable.
                    obj.visible_raycast = bool(is_ray_source)
            except (ReferenceError, TypeError):
                continue

        context.view_layer.pass_alpha_threshold = alpha_threshold_pass_value(alpha_threshold)
        scene.render.film_transparent = False
        scene.render.use_compositing = False
        if hasattr(scene.render, "use_motion_blur"):
            scene.render.use_motion_blur = False
        temporary_world = _make_black_world(bpy)
        scene.world = temporary_world

        render_width, render_height = width, height
        ground_center = _ground_ray_for_pixel(
            scene, camera, int(render_width * 0.5),
            int(render_height * 0.5), render_width, render_height,
        )
        if ground_center is None:
            raise RuntimeError("The camera view does not intersect the ground plane")
        plane, plane_mesh, plane_material = _make_ground_plane(
            bpy, scene, ground_center,
            max(10000.0, float(getattr(camera.data, "ortho_scale", 10.0)) * 1000.0)
        )
        plane.hide_render = False
        if hasattr(plane, "visible_camera"):
            plane.visible_camera = True
        if hasattr(plane, "visible_shadow"):
            plane.visible_shadow = False
        if hasattr(plane, "visible_raycast"):
            plane.visible_raycast = False

        try:
            view_layer.update()
        except Exception:
            pass
        try:
            depsgraph = context.evaluated_depsgraph_get()
            depsgraph.update()
        except Exception:
            depsgraph = context.evaluated_depsgraph_get()

        # Ray-cast results for Geometry Nodes instances can refer to the
        # instanced source object rather than the instancer. Include both IDs
        # when the instance parent belongs to the selected source hierarchy.
        # Re-evaluate after the source hierarchy has been revealed: hidden
        # instancers may only publish their instances after this depsgraph update.
        late_instance_source_ids = set()
        try:
            for instance in depsgraph.object_instances:
                if not bool(getattr(instance, "is_instance", False)):
                    continue
                parent = getattr(instance, "parent", None)
                parent_original = getattr(parent, "original", parent)
                try:
                    parent_id = int(parent_original.as_pointer())
                except Exception:
                    parent_id = id(parent_original)
                if parent_id not in source_ids:
                    continue
                instance_object = getattr(instance, "object", None)
                if instance_object is None:
                    continue
                instance_original = getattr(instance_object, "original", instance_object)
                try:
                    instance_id = int(instance_original.as_pointer())
                except Exception:
                    instance_id = id(instance_original)
                if instance_id not in ray_source_ids:
                    late_instance_source_ids.add(instance_id)
                source_ids.add(instance_id)
                ray_source_ids.add(instance_id)
                try:
                    source_ids.add(int(instance_object.as_pointer()))
                    ray_source_ids.add(int(instance_object.as_pointer()))
                except Exception:
                    pass
        except Exception:
            pass

        if late_instance_source_ids:
            # Some GN collection sources only become explicit scene objects
            # after their parent is evaluated. Make those datablocks shadow-
            # visible before launching the ground-shadow render.
            for obj in scene.objects:
                try:
                    pointer = int(obj.as_pointer())
                except Exception:
                    pointer = id(obj)
                if pointer not in late_instance_source_ids:
                    continue
                try:
                    obj.hide_render = False
                    if hasattr(obj, "visible_camera"):
                        obj.visible_camera = False
                    if hasattr(obj, "visible_shadow"):
                        obj.visible_shadow = True
                    if hasattr(obj, "visible_raycast"):
                        obj.visible_raycast = True
                except (ReferenceError, AttributeError):
                    pass
            try:
                view_layer.update()
                depsgraph = context.evaluated_depsgraph_get()
                depsgraph.update()
            except Exception:
                pass

        from .capture import render_current_rgba
        width, height, rgba = render_current_rgba(
            context,
            do_render=True,
            unpremultiply=False,
            temp_dir=temp_dir,
            temp_prefix=f"silhouette_{token}",
        )
        shadow_mask, mask_cutoff = _make_shadow_mask(rgba, width, height)

        # Preview geometry comes directly from the rendered ground-shadow mask.
        # It is kept separate from ray resolution so building a viewport preview
        # does not pay for the expensive source-surface ray casts.
        if preview_callback is not None:
            traced_preview = trace_silhouette_mask_loops(
                width, height, shadow_mask, small_hole_area=0
            )
            for boundary_pixels, _signed_area in traced_preview:
                loop = []
                preview_pixels = sample_silhouette_boundary_pixels(
                    boundary_pixels, SILHOUETTE_SAMPLE_STEP
                )
                for px, py, _pixel_index in preview_pixels:
                    ground_point = _ground_ray_for_pixel(
                        scene, camera, int(px), int(py), width, height
                    )
                    if ground_point is None:
                        continue
                    loop.append((float(ground_point.x), float(ground_point.y), 0.003))
                if len(loop) >= 3:
                    preview_world_loops.append(loop)

            cx = max(0, min(width - 1, width // 2))
            cy = max(0, min(height - 1, height // 2))
            center_pixel = _ground_ray_for_pixel(scene, camera, cx, cy, width, height)
            neighbours = []
            if center_pixel is not None and cx + 1 < width:
                point = _ground_ray_for_pixel(scene, camera, cx + 1, cy, width, height)
                if point is not None:
                    neighbours.append(float((point - center_pixel).length))
            if center_pixel is not None and cy + 1 < height:
                point = _ground_ray_for_pixel(scene, camera, cx, cy + 1, width, height)
                if point is not None:
                    neighbours.append(float((point - center_pixel).length))
            if neighbours:
                preview_line_radius = max(1.0e-5, min(neighbours) * 0.5)

        if resolve_points:
            # Convert screen-space ray hits into VID source coordinates.
            from .depth_capture import _camera_world_z_to_screen_scale
            pixels_per_world_z = _camera_world_z_to_screen_scale(scene, camera, height)
            ray_cache = {}

            def resolve_surface_point(x, y, pixel_index):
                key = (int(x), int(y))
                if key in ray_cache:
                    return ray_cache[key]
                ground = _ground_ray_for_pixel(scene, camera, x, y, width, height)
                if ground is None:
                    ray_cache[key] = None
                    return None
                origin = ground + light_direction * 1.0e-4
                best_location = None
                best_z = -float("inf")
                travelled = 0.0
                for _hit_index in range(256):
                    hit, location, _normal, _face, hit_object, _matrix = scene.ray_cast(
                        depsgraph, origin, light_direction, distance=1.0e6 - travelled
                    )
                    if not hit:
                        break
                    try:
                        hit_pointer = int(hit_object.as_pointer())
                        original = getattr(hit_object, "original", None)
                        if original is not None:
                            hit_pointer = int(original.as_pointer())
                    except Exception:
                        hit_pointer = id(hit_object)
                    if hit_pointer in source_ids:
                        z = float(location.z)
                        if math.isfinite(z) and z > best_z:
                            best_z = z
                            best_location = location.copy()
                    step = max(1.0e-4, float((location - origin).length) + 1.0e-4)
                    travelled += step
                    origin = location + light_direction * 1.0e-4
                    if travelled >= 1.0e6:
                        break
                if best_location is None:
                    ray_cache[key] = None
                    return None
                coordinate = world_to_camera_view(scene, camera, best_location)
                projected = (float(coordinate.x), float(coordinate.y), float(coordinate.z), best_z)
                if not all(math.isfinite(value) for value in projected) or coordinate.z <= 0.0:
                    ray_cache[key] = None
                    return None
                sx, source_row = _remap_camera_coordinate_to_output(
                    coordinate,
                    base_camera_frame,
                    shadow_camera_frame,
                    output_width,
                    output_height,
                )
                projected_z = int(round(best_z * pixels_per_world_z))
                resolved = (sx, source_row, projected_z)
                ray_cache[key] = resolved
                return resolved

            points = build_silhouette_points(
                width,
                height,
                shadow_mask,
                resolve_surface_point,
                small_hole_area=0,
                sample_step=SILHOUETTE_SAMPLE_STEP,
                diagnostics=ray_stats,
            )
            if not points:
                raise RuntimeError(
                    "Silhouette vectorization found a shadow, but no valid 3D surface points. "
                    "Check the Sun direction and source-object ray visibility."
                )
        if warning_callback is not None and resolve_points:
            warning_callback(
                f"Silhouette mask threshold={mask_cutoff}; "
                f"samples={ray_stats['samples']}; direct hits={ray_stats['direct_hits']}; "
                f"8-neighbour recoveries={ray_stats['neighbor_recovered']}; "
                f"unresolved={ray_stats['missed']}"
            )
    finally:
        scene.world = original_world
        scene.render.resolution_x = original_resolution_x
        if original_ortho_scale is not None:
            try:
                camera.data.ortho_scale = original_ortho_scale
            except Exception:
                pass
        scene.render.film_transparent = original_film_transparent
        scene.render.use_compositing = original_use_compositing
        if original_motion_blur is not None:
            try:
                scene.render.use_motion_blur = original_motion_blur
            except Exception:
                pass
        if original_alpha_threshold is not None:
            try:
                view_layer.pass_alpha_threshold = original_alpha_threshold
            except Exception:
                pass
        if sun is not None:
            if light_shadow_state is not None:
                try:
                    sun.data.use_shadow = light_shadow_state
                except Exception:
                    pass
            if light_angle_state is not None:
                try:
                    sun.data.angle = light_angle_state
                except Exception:
                    pass
        _restore_cycles_shadow_settings(cycles_settings, original_cycles_settings)
        for state in reversed(object_states):
            obj = state["object"]
            try:
                obj.hide_render = state["hide_render"]
                if state["visible_camera"] is not None:
                    obj.visible_camera = state["visible_camera"]
                if state["visible_shadow"] is not None:
                    obj.visible_shadow = state["visible_shadow"]
                if state["visible_raycast"] is not None:
                    obj.visible_raycast = state["visible_raycast"]
            except (ReferenceError, AttributeError):
                pass
        if plane is not None:
            try:
                bpy.data.objects.remove(plane, do_unlink=True)
            except Exception:
                pass
        if plane_mesh is not None:
            try:
                bpy.data.meshes.remove(plane_mesh)
            except Exception:
                pass
        if plane_material is not None:
            try:
                bpy.data.materials.remove(plane_material)
            except Exception:
                pass
        if temporary_sun_data is not None and sun is not None:
            try:
                bpy.data.objects.remove(sun, do_unlink=True)
            except Exception:
                pass
        if temporary_sun_data is not None:
            try:
                if temporary_sun_data.users == 0:
                    bpy.data.lights.remove(temporary_sun_data)
            except Exception:
                pass
        if temporary_world is not None:
            try:
                bpy.data.worlds.remove(temporary_world)
            except Exception:
                pass
        try:
            view_layer.update()
            context.evaluated_depsgraph_get().update()
        except Exception:
            pass

    if preview_callback is not None:
        preview_callback(preview_world_loops, preview_line_radius)
    return points
