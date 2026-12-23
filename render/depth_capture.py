# SPDX-License-Identifier: MIT
from __future__ import annotations

from .display import begin_visual_render, restore_render_display, render_with_ui_feedback

import glob
import math
import os
import tempfile
from dataclasses import dataclass, field

from .depth_utils import _camera_depth_range, _iter_check_objects


@dataclass
class ZCaptureResult:
    width: int
    height: int
    z_words: bytearray
    warnings: list[str] = field(default_factory=list)
    near: float = 0.0
    far: float = 0.0
    min_z_word: int = 0
    max_z_word: int = 0
    method: str = ""


def _pack_zword_from_depth(depth: float) -> int:
    """Pack renderer camera-space Z with the original vid.bmi formula."""
    if not math.isfinite(depth):
        return 0
    depth = max(0.0, float(depth))
    zw = int(math.floor(depth * 8.0 + 1024.0))
    return max(0, min(65535, zw))


def _source_alpha_visible(source_rgba: bytes | bytearray | None, pixel_index: int, threshold: int = 8) -> bool:
    if source_rgba is None:
        return True
    try:
        return int(source_rgba[pixel_index * 4 + 3]) > int(threshold)
    except Exception:
        return False


def _fill_missing_depths_nearest(width: int, height: int, visible: bytes | bytearray, depths: list[float], fallback_depth: float, max_radius: int = 4) -> tuple[int, int]:
    """Fill visible pixels that missed ray/Z sampling from nearest valid neighbours.

    The previous average fill could create bright/dark stripes on alpha edges when
    semi-transparent border pixels had no geometry hit.  Neighbour fill keeps
    the edge depth continuous with the adjacent valid surface; average fill is
    used only when no nearby valid sample exists.
    """
    total = min(width * height, len(depths), len(visible))
    valid = [False] * total
    for i in range(total):
        d = float(depths[i] or 0.0)
        valid[i] = bool(visible[i]) and math.isfinite(d) and d > 0.0
    nearest_count = 0
    average_count = 0
    for i in range(total):
        if not visible[i] or valid[i]:
            continue
        x = i % width
        y = i // width
        chosen = None
        for radius in range(1, max(1, int(max_radius)) + 1):
            vals = []
            y0 = max(0, y - radius)
            y1 = min(height - 1, y + radius)
            x0 = max(0, x - radius)
            x1 = min(width - 1, x + radius)
            for yy in range(y0, y1 + 1):
                for xx in range(x0, x1 + 1):
                    if max(abs(xx - x), abs(yy - y)) != radius:
                        continue
                    ni = yy * width + xx
                    if ni < total and valid[ni]:
                        vals.append(float(depths[ni]))
            if vals:
                chosen = sum(vals) / len(vals)
                nearest_count += 1
                break
        if chosen is None:
            chosen = float(fallback_depth)
            average_count += 1
        depths[i] = float(chosen)
        valid[i] = True
    return nearest_count, average_count


def _write_zword(z_words: bytearray, pixel_index: int, zw: int) -> None:
    z_words[pixel_index * 2] = zw & 0xFF
    z_words[pixel_index * 2 + 1] = (zw >> 8) & 0xFF



def _expected_render_size(scene) -> tuple[int, int]:
    width = int(scene.render.resolution_x * scene.render.resolution_percentage / 100)
    height = int(scene.render.resolution_y * scene.render.resolution_percentage / 100)
    if width <= 0 or height <= 0:
        raise RuntimeError("Invalid render resolution for Z capture")
    return width, height


def _find_z_output_file(tmpdir: str, prefix: str) -> str:
    patterns = [
        os.path.join(tmpdir, prefix + "*.exr"),
        os.path.join(tmpdir, prefix + "*"),
    ]
    candidates: list[str] = []
    for pat in patterns:
        candidates.extend(glob.glob(pat))
    candidates = [p for p in candidates if os.path.isfile(p)]
    if not candidates:
        raise RuntimeError("Compositor Z pass did not write an EXR file")
    candidates.sort(key=lambda p: (os.path.getmtime(p), os.path.getsize(p)), reverse=True)
    return candidates[0]


def _image_pixels_top_to_bottom(img, width: int, height: int) -> list[float]:
    pixels = list(img.pixels[:])
    if len(pixels) < width * height * 4:
        raise RuntimeError(f"Z pass EXR has too few pixels: got {len(pixels)}, expected {width * height * 4}")
    # Blender image pixels are bottom-to-top.  VID streams and source_rgba use top-to-bottom rows.
    out = [0.0] * (width * height)
    for y in range(height):
        src_y = height - 1 - y
        for x in range(width):
            out[y * width + x] = float(pixels[(src_y * width + x) * 4])
    return out


def _get_or_create_compositor_tree(bpy, scene):
    """Return (tree, temp_tree) for Blender 4.x scene.node_tree and Blender 5.x compositing_node_group."""
    # Blender 4.x and earlier: Scene owns the compositor node tree.
    if hasattr(scene, "node_tree"):
        try:
            scene.use_nodes = True
        except Exception:
            pass
        tree = getattr(scene, "node_tree", None)
        if tree is None:
            raise RuntimeError("Scene compositor node tree is unavailable")
        return tree, None

    # Blender 5.x: compositor node tree became a standalone datablock assigned
    # through Scene.compositing_node_group.  Do not use scene.node_tree here.
    tree = getattr(scene, "compositing_node_group", None)
    if tree is None:
        tree = bpy.data.node_groups.new(name="LocolandVID_TEMP_ZPass_Compositor", type="CompositorNodeTree")
        scene.compositing_node_group = tree
        return tree, tree
    return tree, None


def _set_file_output_path_compat(file_out, tmpdir: str, prefix: str) -> None:
    """Set File Output node path on both Blender 4.x and Blender 5.x APIs."""
    for attr, value in (("base_path", tmpdir), ("directory", tmpdir), ("file_name", prefix)):
        try:
            setattr(file_out, attr, value)
        except Exception:
            pass
    try:
        file_out.file_slots[0].path = prefix
    except Exception:
        pass
    try:
        file_out.file_output_items[0].name = prefix
    except Exception:
        pass


def _capture_renderer_z_pass_exr(context, width: int, height: int, source_rgba: bytes | bytearray | None):
    """Capture Blender's real renderer Z pass, not color, luma, ray-cast, or shader preview.

    This mirrors the 3ds Max BMI exporter model: use the renderer-produced per-pixel
    Z buffer, mask it by the final visible sprite alpha, fill isolated missing
    samples from nearby valid depths, then write floor(z * 8 + 1024).
    """
    import bpy

    scene = context.scene
    view_layer = context.view_layer
    objects = _iter_check_objects(context)
    if not objects:
        raise RuntimeError("No renderable objects found for renderer Z pass capture")
    object_names = ", ".join(obj.name for obj in objects)
    near, far = _camera_depth_range(context, objects)

    old_use_nodes = getattr(scene, "use_nodes", None)
    old_compositing_node_group = getattr(scene, "compositing_node_group", None) if hasattr(scene, "compositing_node_group") else None
    old_render_use_compositing = getattr(scene.render, "use_compositing", None)
    old_use_pass_z = getattr(view_layer, "use_pass_z", None)
    old_filepath = scene.render.filepath
    old_film = scene.render.film_transparent
    old_file_format = scene.render.image_settings.file_format
    old_color_mode = scene.render.image_settings.color_mode
    old_color_depth = scene.render.image_settings.color_depth
    old_view_transform = getattr(scene.view_settings, "view_transform", None)
    old_look = getattr(scene.view_settings, "look", None)
    old_exposure = getattr(scene.view_settings, "exposure", None)
    old_gamma = getattr(scene.view_settings, "gamma", None)

    tmpdir = tempfile.mkdtemp(prefix="locoland_vid_zpass_")
    prefix = "zpass_"
    added_nodes = []
    added_links = []
    img = None
    tree = None
    temp_tree = None

    try:
        try:
            view_layer.use_pass_z = True
        except Exception:
            pass
        try:
            if old_render_use_compositing is not None:
                scene.render.use_compositing = True
        except Exception:
            pass
        tree, temp_tree = _get_or_create_compositor_tree(bpy, scene)

        nodes = tree.nodes
        links = tree.links
        rlayers = nodes.new(type="CompositorNodeRLayers")
        added_nodes.append(rlayers)
        file_out = nodes.new(type="CompositorNodeOutputFile")
        added_nodes.append(file_out)
        _set_file_output_path_compat(file_out, tmpdir, prefix)
        file_out.format.file_format = "OPEN_EXR"
        try:
            file_out.format.color_mode = "BW"
        except Exception:
            try:
                file_out.format.color_mode = "RGBA"
            except Exception:
                pass
        try:
            file_out.format.color_depth = "32"
        except Exception:
            pass
        try:
            file_out.format.exr_codec = "ZIP"
        except Exception:
            pass

        z_socket = (rlayers.outputs.get("Depth") or rlayers.outputs.get("Z") or
                    rlayers.outputs.get("Mist"))
        if z_socket is None:
            available = ", ".join(sock.name for sock in rlayers.outputs)
            raise RuntimeError(f"Render Layers node has no Z/Depth output; available: {available}")
        link = links.new(z_socket, file_out.inputs[0])
        added_links.append(link)

        # Store unclamped linear values.  View transform should not affect an EXR data pass,
        # but forcing Standard prevents accidental display-transform conversion on some builds.
        for attr, value in (("view_transform", "Standard"), ("look", "None")):
            try:
                setattr(scene.view_settings, attr, value)
            except Exception:
                pass
        try:
            scene.view_settings.exposure = 0.0
            scene.view_settings.gamma = 1.0
        except Exception:
            pass
        scene.render.film_transparent = True
        context.view_layer.update()
        _old_display_mode = begin_visual_render(context, "Z pass")
        try:
            render_with_ui_feedback(context, write_still=False, label="Z pass")
        finally:
            restore_render_display(context, _old_display_mode)

        z_path = _find_z_output_file(tmpdir, prefix)
        img = bpy.data.images.load(z_path, check_existing=False)
        img_w, img_h = int(img.size[0]), int(img.size[1])
        if img_w != width or img_h != height:
            raise RuntimeError(f"Z pass EXR size changed from {width}x{height} to {img_w}x{img_h}")
        depth_values = _image_pixels_top_to_bottom(img, width, height)

        total = width * height
        visible = bytearray(total)
        valid_depths: list[float] = []
        clip_end = float(getattr(scene.camera.data, "clip_end", 500.0) if scene.camera else 500.0)
        # Eevee/Cycles Z pass background is usually clip_end or a very large value.
        # Accept only source-visible pixels with finite positive depth inside a loose clip window.
        for i, depth in enumerate(depth_values):
            if not _source_alpha_visible(source_rgba, i):
                continue
            visible[i] = 1
            if math.isfinite(depth) and depth > 0.0 and depth < max(clip_end * 1.01, 1.0):
                valid_depths.append(float(depth))

        if not any(visible):
            raise RuntimeError("No source-visible pixels for renderer Z pass capture")
        if not valid_depths:
            raise RuntimeError("Renderer Z pass contained no valid visible depth samples")

        avg_depth = sum(valid_depths) / max(1, len(valid_depths))
        depths = [0.0] * total
        invalid_visible_count = 0
        for i, depth in enumerate(depth_values):
            if not visible[i]:
                continue
            use_depth = float(depth)
            if math.isfinite(use_depth) and use_depth > 0.0 and use_depth < max(clip_end * 1.01, 1.0):
                depths[i] = use_depth
            else:
                invalid_visible_count += 1
        nearest_fill_count, average_fill_count = _fill_missing_depths_nearest(width, height, visible, depths, avg_depth, max_radius=4)
        z_words = bytearray(total * 2)
        z_words[:] = (0).to_bytes(2, "little") * total
        minzw = 65535
        maxzw = 0
        written_count = 0

        for i, use_depth in enumerate(depths):
            if not visible[i]:
                continue
            if not (math.isfinite(use_depth) and use_depth > 0.0):
                use_depth = avg_depth
                average_fill_count += 1
            zw = _pack_zword_from_depth(use_depth)
            _write_zword(z_words, i, zw)
            minzw = min(minzw, zw)
            maxzw = max(maxzw, zw)
            written_count += 1

        warnings: list[str] = []
        if minzw == maxzw:
            warnings.append("Renderer Z pass is flat over visible pixels; check camera/object depth or render engine Z pass.")
        if nearest_fill_count:
            warnings.append(f"Renderer Z edge cleanup filled {nearest_fill_count} visible edge pixel(s) from nearest valid depth.")
        if average_fill_count:
            warnings.append(f"Renderer Z pass filled {average_fill_count} visible pixel(s) with average depth, matching vid.bmi missing-Z fallback behavior.")

        meta = {
            "method": "renderer-zpass-exr-direct",
            "near": near,
            "far": far,
            "min_z_word": minzw if written_count else 0,
            "max_z_word": maxzw if written_count else 0,
            "visible_count": int(sum(1 for v in visible if v)),
            "valid_depth_count": len(valid_depths),
            "written_count": written_count,
            "nearest_fill_count": nearest_fill_count,
            "average_fill_count": average_fill_count,
            "invalid_visible_count": invalid_visible_count,
            "object_names": object_names,
            "zpass_file": os.path.basename(z_path),
        }
        return z_words, warnings, meta
    finally:
        if img is not None:
            try:
                bpy.data.images.remove(img)
            except Exception:
                pass
        try:
            if tree is not None:
                for link in added_links:
                    try:
                        tree.links.remove(link)
                    except Exception:
                        pass
                for node in added_nodes:
                    try:
                        tree.nodes.remove(node)
                    except Exception:
                        pass
        except Exception:
            pass
        try:
            if old_use_pass_z is not None:
                view_layer.use_pass_z = old_use_pass_z
        except Exception:
            pass
        try:
            if old_use_nodes is not None and hasattr(scene, "use_nodes"):
                scene.use_nodes = old_use_nodes
        except Exception:
            pass
        try:
            if old_render_use_compositing is not None:
                scene.render.use_compositing = old_render_use_compositing
        except Exception:
            pass
        try:
            if hasattr(scene, "compositing_node_group"):
                scene.compositing_node_group = old_compositing_node_group
        except Exception:
            pass
        try:
            if temp_tree is not None:
                bpy.data.node_groups.remove(temp_tree)
        except Exception:
            pass
        scene.render.filepath = old_filepath
        scene.render.film_transparent = old_film
        try:
            scene.render.image_settings.file_format = old_file_format
            scene.render.image_settings.color_mode = old_color_mode
            scene.render.image_settings.color_depth = old_color_depth
        except Exception:
            pass
        try:
            if old_view_transform is not None:
                scene.view_settings.view_transform = old_view_transform
            if old_look is not None:
                scene.view_settings.look = old_look
            if old_exposure is not None:
                scene.view_settings.exposure = old_exposure
            if old_gamma is not None:
                scene.view_settings.gamma = old_gamma
        except Exception:
            pass
        try:
            for p in glob.glob(os.path.join(tmpdir, "*")):
                try:
                    os.remove(p)
                except OSError:
                    pass
            os.rmdir(tmpdir)
        except OSError:
            pass
        context.view_layer.update()


def _camera_ray_for_pixel(scene, cam, width: int, height: int, x: int, y: int):
    """Return a world-space camera ray for one render pixel without viewport context."""
    from mathutils import Vector
    frame = cam.data.view_frame(scene=scene)
    min_x = min(float(v.x) for v in frame)
    max_x = max(float(v.x) for v in frame)
    min_y = min(float(v.y) for v in frame)
    max_y = max(float(v.y) for v in frame)
    u = (float(x) + 0.5) / max(1.0, float(width))
    v = 1.0 - ((float(y) + 0.5) / max(1.0, float(height)))
    lx = min_x + (max_x - min_x) * u
    ly = min_y + (max_y - min_y) * v
    cam_mw = cam.matrix_world
    if getattr(cam.data, "type", "ORTHO") == "ORTHO":
        origin = cam_mw @ Vector((lx, ly, 0.0))
        direction = (cam_mw.to_quaternion() @ Vector((0.0, 0.0, -1.0))).normalized()
    else:
        lz = float(frame[0].z) if frame else -1.0
        target = cam_mw @ Vector((lx, ly, lz))
        origin = cam_mw.translation.copy()
        direction = (target - origin).normalized()
    return origin, direction


def _capture_z_words_raycast_depth(context, width: int, height: int, source_rgba: bytes | bytearray | None):
    """Geometry-backed Max/BitmapIO-style Z capture.

    ASM/vid.bmi audit: inline Object Z is not raw camera distance.  The original
    code reconstructs the visible point, projects the same world X/Y at Z=0 to
    the screen, and stores floor((ground_screen_y - pixel_screen_y) * 8 + 1024).
    This matches object height from zero coordinate in current camera projection.
    """
    scene = context.scene
    cam = scene.camera
    if cam is None:
        raise RuntimeError("No active camera for raycast Z capture")
    if source_rgba is None or len(source_rgba) < width * height * 4:
        raise RuntimeError("Raycast Z capture requires the final source RGBA visibility mask")
    objects = _iter_check_objects(context)
    if not objects:
        raise RuntimeError("No renderable objects found for raycast Z capture")
    object_names = ", ".join(obj.name for obj in objects)
    near, far = _camera_depth_range(context, objects)
    depsgraph = context.evaluated_depsgraph_get()
    clip_end = float(getattr(cam.data, "clip_end", 500.0))
    ground_z = 0.0
    from mathutils import Vector
    from bpy_extras.object_utils import world_to_camera_view
    total = width * height
    depths = [0.0] * total
    visible = bytearray(total)
    valid_depths: list[float] = []
    miss_count = 0

    for i in range(total):
        if not _source_alpha_visible(source_rgba, i):
            continue
        visible[i] = 1
        x = i % width
        y = i // width
        origin, direction = _camera_ray_for_pixel(scene, cam, width, height, x, y)
        try:
            hit, loc, _normal, _face, _obj, _matrix = scene.ray_cast(depsgraph, origin, direction, distance=max(1.0, clip_end * 2.0))
        except TypeError:
            # Older Blender signatures omit the depsgraph argument.
            hit, loc, _normal, _face, _obj, _matrix = scene.ray_cast(origin, direction, distance=max(1.0, clip_end * 2.0))
        if not hit:
            miss_count += 1
            continue
        hit_ndc = world_to_camera_view(scene, cam, loc)
        hit_y = (1.0 - float(hit_ndc.y)) * float(height)
        ground_loc = Vector((float(loc.x), float(loc.y), float(ground_z)))
        ground_ndc = world_to_camera_view(scene, cam, ground_loc)
        ground_y = (1.0 - float(ground_ndc.y)) * float(height)
        depth = max(0.0, float(ground_y) - float(hit_y))
        if math.isfinite(depth):
            depths[i] = depth
            valid_depths.append(depth)
        else:
            miss_count += 1

    if not any(visible):
        raise RuntimeError("No source-visible pixels for raycast Z capture")
    if not valid_depths:
        raise RuntimeError("Raycast Z capture had no valid visible hit samples")

    avg_depth = sum(valid_depths) / max(1, len(valid_depths))
    nearest_fill_count, average_fill_count = _fill_missing_depths_nearest(width, height, visible, depths, avg_depth, max_radius=4)
    z_words = bytearray(total * 2)
    minzw = 65535
    maxzw = 0
    written_count = 0
    for i in range(total):
        if not visible[i]:
            continue
        depth = depths[i]
        if not (math.isfinite(depth) and depth > 0.0):
            depth = avg_depth
            average_fill_count += 1
        zw = _pack_zword_from_depth(depth)
        _write_zword(z_words, i, zw)
        minzw = min(minzw, zw)
        maxzw = max(maxzw, zw)
        written_count += 1

    warnings = ["Used ASM/Max BitmapIO ground-plane projected Z: screenY(worldXY@Z=0) - screenY(hit), not camera distance."]
    if nearest_fill_count:
        warnings.append(f"Raycast Z edge cleanup filled {nearest_fill_count} visible edge pixel(s) from nearest valid depth.")
    if average_fill_count:
        warnings.append(f"Raycast Z filled {average_fill_count} visible pixel(s) with average depth after ray miss/invalid depth.")
    if minzw == maxzw:
        warnings.append("Raycast Z capture is flat over visible pixels; check camera/object depth.")
    meta = {
        "method": "scene-raycast-ground-plane-zheight",
        "ground_z": ground_z,
        "near": near,
        "far": far,
        "min_z_word": minzw if written_count else 0,
        "max_z_word": maxzw if written_count else 0,
        "visible_count": int(sum(1 for v in visible if v)),
        "valid_depth_count": len(valid_depths),
        "written_count": written_count,
        "nearest_fill_count": nearest_fill_count,
        "average_fill_count": average_fill_count,
        "ray_miss_count": miss_count,
        "object_names": object_names,
    }
    return z_words, warnings, meta


def capture_z_words_for_current_view(context, vid_output_path: str, index: int, source_rgba: bytes | bytearray | None = None) -> ZCaptureResult:
    """Capture AS1 inline Z words for the current camera view.

    the exporter uses the Max BitmapIO principle recovered from vid.bmi: visible
    geometry is reconstructed/raycasted, projected to the Z=0 ground plane, and
    stored as floor((ground_screen_y - pixel_screen_y) * 8 + 1024).
    No luminance/color relief is used.
    """
    scene = context.scene
    width, height = _expected_render_size(scene)

    warnings: list[str] = []
    try:
        z_words, rwarnings, meta = _capture_z_words_raycast_depth(context, width, height, source_rgba)
        warnings.extend(rwarnings)
    except Exception as ray_exc:
        warnings.append(f"Ground-plane raycast Z capture failed: {ray_exc}")
        try:
            z_words, rwarnings, meta = _capture_renderer_z_pass_exr(context, width, height, source_rgba)
            warnings.extend(rwarnings)
            warnings.append("Fallback renderer EXR Z is camera-distance based and is not the preferred Max BitmapIO ground-plane path.")
        except Exception as exc:
            raise RuntimeError(
                "VID-Z capture failed; refusing to write an invalid depth stream. "
                f"ground_plane_raycast_error={ray_exc}; renderer_zpass_error={exc}"
            ) from exc

    minzw = int(meta.get("min_z_word", 0))
    maxzw = int(meta.get("max_z_word", 0))
    near = float(meta.get("near", 0.0))
    far = float(meta.get("far", 0.0))
    method = str(meta.get("method", "unknown"))

    # Diagnostics stay in memory; the export directory receives only the VID.
    return ZCaptureResult(width, height, z_words, warnings, near, far, minzw, maxzw, method)
