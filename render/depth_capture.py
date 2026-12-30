# SPDX-License-Identifier: MIT
"""Capture inline VID-Z from Cycles' world-space Position pass."""
from __future__ import annotations

import glob
import math
import os
import shutil
import tempfile
from dataclasses import dataclass, field

from .display import begin_visual_render, restore_render_display, render_with_ui_feedback
from ..vid.constants import (
    VID_ALPHA_THRESHOLD_BYTE,
    alpha_threshold_for_settings,
    alpha_threshold_pass_value,
)


@dataclass
class ZCaptureResult:
    """Result and diagnostics for one frame's inline depth words."""

    width: int
    height: int
    z_words: bytearray
    shadow_z_words: bytearray | None = None
    warnings: list[str] = field(default_factory=list)
    near: float = 0.0
    far: float = 0.0
    min_z_word: int = 0
    max_z_word: int = 0
    method: str = "cycles-world-position-pass"
    world_z_values: list[float] = field(default_factory=list)
    valid_samples: bytearray = field(default_factory=bytearray)


def _pack_zword_from_depth(depth_pixels: float) -> int:
    """Pack signed projected world height using the legacy VID-Z scale.

    VID stores this value as an unsigned WORD whose decoded signed height is
    ``word / 8 - 128``. Negative heights are representable and must not be
    clamped to the ground plane before packing.
    """
    if not math.isfinite(depth_pixels):
        return 0
    raw_word = int(math.floor(float(depth_pixels) * 8.0 + 1024.0))
    # Reserve WORD zero as the invalid-sample sentinel used by shadow_z_words.
    # The lowest representable signed height (-128) therefore uses WORD one;
    # it decodes to the same integer height after dropping the three fraction bits.
    return max(1, min(65535, raw_word))


def _source_alpha_visible(
    source_rgba: bytes | bytearray | None,
    pixel_index: int,
    threshold: int = VID_ALPHA_THRESHOLD_BYTE,
) -> bool:
    """Mask data passes to pixels visible in the final color render."""
    if source_rgba is None:
        return True
    try:
        return int(source_rgba[pixel_index * 4 + 3]) > int(threshold)
    except Exception:
        return False


def _fill_missing_depths_nearest(
    width: int,
    height: int,
    visible: bytes | bytearray,
    depths: list[float],
    valid_samples: bytes | bytearray,
    fallback_depth: float,
    max_radius: int = 8,
) -> tuple[int, int]:
    """Fill visible pixels without a valid Position/Depth sample.

    A world height of zero is valid, so sample validity must never be inferred
    from the height value itself. It is determined by the independent camera
    Depth pass and supplied through ``valid_samples``.
    """
    total = min(width * height, len(depths), len(visible), len(valid_samples))
    valid = [False] * total
    for i in range(total):
        value = float(depths[i])
        valid[i] = (
            bool(visible[i])
            and bool(valid_samples[i])
            and math.isfinite(value)
        )

    # Keep the original samples immutable as sources. Otherwise an early
    # nearest-neighbour replacement can become the source for a later pixel,
    # allowing one invalid area to propagate arbitrarily far across the frame.
    source_valid = valid[:]
    nearest_count = 0
    fallback_count = 0
    radius_limit = max(1, int(max_radius))
    for i in range(total):
        if not visible[i] or valid[i]:
            continue
        x = i % width
        y = i // width
        chosen = None
        for radius in range(1, radius_limit + 1):
            nearest_distance = float("inf")
            nearest_values = []
            for yy in range(max(0, y - radius), min(height - 1, y + radius) + 1):
                for xx in range(max(0, x - radius), min(width - 1, x + radius) + 1):
                    if max(abs(xx - x), abs(yy - y)) != radius:
                        continue
                    ni = yy * width + xx
                    if ni >= total or not source_valid[ni]:
                        continue
                    distance = (xx - x) ** 2 + (yy - y) ** 2
                    if distance < nearest_distance:
                        nearest_distance = distance
                        nearest_values = [float(depths[ni])]
                    elif distance == nearest_distance:
                        nearest_values.append(float(depths[ni]))
            if nearest_values:
                # Median avoids averaging unrelated foreground/background layers
                # when several equally close samples surround a missing pixel.
                nearest_values.sort()
                middle = len(nearest_values) // 2
                if len(nearest_values) & 1:
                    chosen = nearest_values[middle]
                else:
                    chosen = 0.5 * (nearest_values[middle - 1] + nearest_values[middle])
                nearest_count += 1
                break
        if chosen is None:
            chosen = float(fallback_depth)
            fallback_count += 1
        depths[i] = float(chosen)
        valid[i] = True
    return nearest_count, fallback_count


def _expected_render_size(scene) -> tuple[int, int]:
    width = int(scene.render.resolution_x * scene.render.resolution_percentage / 100)
    height = int(scene.render.resolution_y * scene.render.resolution_percentage / 100)
    if width <= 0 or height <= 0:
        raise RuntimeError("Invalid render resolution for VID-Z capture")
    return width, height


def _find_position_output_file(tmpdir: str, prefix: str) -> str:
    candidates = [
        path for path in glob.glob(os.path.join(tmpdir, prefix + "*.exr"))
        if os.path.isfile(path) and os.path.getsize(path) > 0
    ]
    if not candidates:
        raise RuntimeError("Compositor Position pass did not write an OpenEXR file")
    candidates.sort(key=lambda path: (os.path.getmtime(path), os.path.getsize(path)), reverse=True)
    return candidates[0]


def find_color_output_file(tmpdir: str, prefix: str) -> str:
    """Find the temporary compositor EXR containing premultiplied RGBA color."""
    candidates = [
        path for path in glob.glob(os.path.join(tmpdir, prefix + "*.exr"))
        if os.path.isfile(path) and os.path.getsize(path) > 0
    ]
    if not candidates:
        raise RuntimeError(
            "Temporary compositor did not write the premultiplied RGBA color OpenEXR"
        )
    candidates.sort(
        key=lambda path: (os.path.getmtime(path), os.path.getsize(path)),
        reverse=True,
    )
    return candidates[0]


def _get_or_create_compositor_tree(bpy, scene):
    """Return an isolated compositor tree, preserving the scene's original graph.

    Blender 5.x stores the scene compositor as a standalone CompositorNodeTree.
    Work on a temporary copy so user nodes, links and settings are never edited
    by VID-Z capture. The caller restores the original pointer and deletes the
    temporary datablock after the render, including on cancellation/errors.

    Older Blender builds expose an internal scene.node_tree instead. That API
    cannot be swapped for another tree, so temporary nodes are added there and
    individually removed during cleanup.
    """
    if hasattr(scene, "compositing_node_group"):
        original_tree = getattr(scene, "compositing_node_group", None)
        temporary_tree = None
        try:
            if original_tree is not None:
                temporary_tree = original_tree.copy()
                temporary_tree.name = "LocolandVID_TEMP_Position_Compositor"
            else:
                temporary_tree = bpy.data.node_groups.new(
                    name="LocolandVID_TEMP_Position_Compositor",
                    type="CompositorNodeTree",
                )
            scene.compositing_node_group = temporary_tree
            return temporary_tree, temporary_tree, None, original_tree
        except Exception:
            # Never leave the scene pointing at a half-created temporary tree.
            try:
                scene.compositing_node_group = original_tree
            except Exception:
                pass
            if temporary_tree is not None:
                try:
                    bpy.data.node_groups.remove(temporary_tree, do_unlink=True)
                except Exception:
                    pass
            raise

    old_use_nodes = getattr(scene, "use_nodes", None)
    scene.use_nodes = True
    tree = getattr(scene, "node_tree", None)
    if tree is None:
        raise RuntimeError("Scene compositor node tree is unavailable")
    return tree, None, old_use_nodes, None


def _configure_file_output_node(
    file_out, tmpdir: str, prefix: str, slot_name: str = "PositionZ"
):
    """Configure an RGBA OpenEXR output socket on Blender 5.x or older APIs."""
    # Blender 5.0+ replaced the old File Slots collection with dynamic output
    # items. A color socket stores camera Depth and raw world Position.Z in
    # the red and blue channels of a 32-bit RGBA EXR.
    output_items = getattr(file_out, "file_output_items", None)
    if output_items is not None:
        try:
            item = output_items.new("RGBA", slot_name)
            try:
                item.override_node_format = False
                item.save_as_render = False
            except Exception:
                pass
            file_out.directory = tmpdir
            file_out.file_name = prefix
            socket = file_out.inputs.get(item.name)
            if socket is None:
                raise RuntimeError(
                    f"Blender File Output did not create its {slot_name} color input"
                )
            return socket
        except Exception as exc:
            raise RuntimeError(f"Could not configure Blender 5.x Position File Output: {exc}") from exc

    # Blender 4.x and earlier use the original file_slots API.
    try:
        file_out.base_path = tmpdir
        file_out.file_slots[0].path = prefix
    except Exception as exc:
        raise RuntimeError(f"Could not configure legacy Position File Output slot: {exc}") from exc
    return file_out.inputs[0]


def _interface_socket(tree, name: str, direction: str):
    """Find a named interface socket on a Blender 5.x compositor group."""
    interface = getattr(tree, "interface", None)
    items = getattr(interface, "items_tree", ()) if interface is not None else ()
    for item in items:
        if (
            getattr(item, "item_type", None) == "SOCKET"
            and getattr(item, "name", None) == name
            and getattr(item, "in_out", None) == direction
        ):
            return item
    return None


def _ensure_group_image_passthrough(tree, session: dict) -> None:
    """Ensure a Blender 5.x compositor group still forwards its render image.

    File Output is an independent compositor output. The temporary Position
    branch must not remove or blank the ordinary Combined image used by the
    render output, so add a temporary Group Input -> Group Output pass-through
    only when the tree does not already forward an image to its output node.
    """
    group_outputs = [
        node for node in tree.nodes
        if getattr(node, "bl_idname", "") == "NodeGroupOutput"
    ]

    interface = getattr(tree, "interface", None)
    if interface is None or not hasattr(interface, "new_socket"):
        raise RuntimeError("Blender compositor group has no interface API for a temporary image output")

    input_socket = _interface_socket(tree, "Image", "INPUT")
    if input_socket is None:
        input_socket = interface.new_socket(
            name="Image", in_out="INPUT", socket_type="NodeSocketColor"
        )
        session["added_interface_sockets"].append(input_socket)

    output_socket = _interface_socket(tree, "Image", "OUTPUT")
    if output_socket is None:
        output_socket = interface.new_socket(
            name="Image", in_out="OUTPUT", socket_type="NodeSocketColor"
        )
        session["added_interface_sockets"].append(output_socket)

    group_input = next(
        (node for node in tree.nodes if getattr(node, "bl_idname", "") == "NodeGroupInput"),
        None,
    )
    if group_input is None:
        group_input = tree.nodes.new("NodeGroupInput")
        session["added_nodes"].append(group_input)

    if group_outputs:
        group_outputs.sort(
            key=lambda node: not bool(getattr(node, "is_active_output", False))
        )
        group_output = group_outputs[0]
    else:
        group_output = tree.nodes.new("NodeGroupOutput")
        session["added_nodes"].append(group_output)
        try:
            group_output.is_active_output = True
        except Exception:
            pass
    try:
        target = group_output.inputs.get("Image")
    except Exception:
        target = None

    source = group_input.outputs.get("Image")
    if source is None or target is None:
        raise RuntimeError("Could not create temporary compositor Image pass-through sockets")
    if not any(getattr(link, "to_socket", None) == target for link in tree.links):
        session["added_links"].append(tree.links.new(source, target))


def _configure_exr_rgba_output(output_node) -> None:
    """Configure a compositor File Output node for a high precision RGBA EXR."""
    output_format = output_node.format
    try:
        output_format.media_type = "IMAGE"
    except Exception:
        pass
    output_format.file_format = "OPEN_EXR"
    output_format.color_depth = "32"
    try:
        output_format.color_mode = "RGBA"
    except Exception:
        pass
    try:
        output_format.exr_codec = "ZIP"
    except Exception:
        pass
    try:
        output_node.save_as_render = False
    except Exception:
        pass


def _find_final_image_source(tree):
    """Find the image feeding the temporary compositor's final output.

    In Blender 5.x the scene compositor is a node group with a Group Output.
    Older compositor trees use a Composite output node. The returned socket is
    only branched from; the user's normal compositor path is never rewired.
    """
    group_outputs = [
        node for node in tree.nodes
        if getattr(node, "bl_idname", "") == "NodeGroupOutput"
    ]
    group_outputs.sort(
        key=lambda node: not bool(getattr(node, "is_active_output", False))
    )

    output_targets = []
    for node in group_outputs:
        image_socket = node.inputs.get("Image")
        if image_socket is not None:
            output_targets.append(image_socket)
        else:
            output_targets.extend(
                socket for socket in node.inputs
                if getattr(socket, "type", None) == "RGBA"
                or getattr(socket, "bl_socket_idname", "") == "NodeSocketColor"
            )

    if not output_targets:
        composite_nodes = [
            node for node in tree.nodes
            if getattr(node, "bl_idname", "") == "CompositorNodeComposite"
        ]
        for node in composite_nodes:
            image_socket = node.inputs.get("Image")
            if image_socket is not None:
                output_targets.append(image_socket)

    for target in output_targets:
        link = next(
            (item for item in tree.links if getattr(item, "to_socket", None) == target),
            None,
        )
        if link is not None:
            return link.from_socket
    return None


def _add_color_file_output(
    tree, session: dict, tmpdir: str, prefix: str
):
    """Write the final composited image to a temporary RGBA OpenEXR.

    Blender 5.x removed the Alpha Convert node's legacy ``mapping`` RNA
    property. Keep the compositor graph version-independent by writing its
    native premultiplied RGBA output directly. The exporter converts the
    loaded EXR to straight RGB in its pixel-buffer readback path instead.
    This side branch does not alter the scene's regular compositor output.
    """
    source_socket = _find_final_image_source(tree)
    if source_socket is None:
        raise RuntimeError(
            "Could not locate the final compositor Image output for VID color capture"
        )

    color_output = tree.nodes.new(type="CompositorNodeOutputFile")
    session["color_output_node"] = color_output
    color_output.name = "Locoland VID Color Output"
    color_output.label = "Locoland VID Color (Premultiplied RGBA EXR)"
    color_socket = _configure_file_output_node(
        color_output, tmpdir, prefix, slot_name="PremultipliedColor"
    )
    _configure_exr_rgba_output(color_output)

    session["added_links"].append(tree.links.new(source_socket, color_socket))
    return color_output


def _camera_world_z_to_screen_scale(scene, camera, height: int) -> float:
    """Return render pixels per world-Z unit for the active orthographic camera."""
    from mathutils import Vector

    if camera is None or getattr(camera.data, "type", None) != "ORTHO":
        raise RuntimeError("Object with Z requires the Locoland orthographic camera")

    frame = camera.data.view_frame(scene=scene)
    frame_height = max(float(v.y) for v in frame) - min(float(v.y) for v in frame)
    if not math.isfinite(frame_height) or frame_height <= 1.0e-8:
        raise RuntimeError("Could not determine the orthographic camera frame height")

    # Camera local +Y is the image-up direction. Its world-space Z component
    # converts a world-height delta into a screen-vertical delta.
    camera_up_world = camera.matrix_world.to_3x3() @ Vector((0.0, 1.0, 0.0))
    world_z_projection = abs(float(camera_up_world.z))
    if not math.isfinite(world_z_projection) or world_z_projection <= 1.0e-8:
        raise RuntimeError("Camera orientation has no usable world-Z projection")
    return world_z_projection * float(height) / frame_height


def _position_exr_pixels_top_to_bottom(image, width: int, height: int) -> tuple[list[float], list[float]]:
    """Read camera Depth (red) and raw world Position.Z (blue) from the EXR."""
    pixels = list(image.pixels[:])
    expected = width * height * 4
    if len(pixels) < expected:
        raise RuntimeError(
            f"Position/Depth EXR buffer is too short: got {len(pixels)}, expected {expected}"
        )

    world_z = [float("nan")] * (width * height)
    camera_depth = [0.0] * (width * height)
    for y in range(height):
        source_y = height - 1 - y  # Blender Image pixels are bottom-to-top.
        for x in range(width):
            source_index = (source_y * width + x) * 4
            target_index = y * width + x
            camera_depth[target_index] = float(pixels[source_index])
            world_z[target_index] = float(pixels[source_index + 2])
    return world_z, camera_depth


def begin_position_pass_capture(
    context,
    *,
    temp_dir: str | None = None,
    token: str | None = None,
    alpha_threshold: int | None = None,
) -> dict:
    """Attach a temporary Position output to the upcoming color render.

    The Position pass is written in the *same render* used for color. This avoids
    CPU ray-casting and avoids a second render for each animation frame or view.
    """
    import bpy

    scene = context.scene
    view_layer = context.view_layer
    if alpha_threshold is None:
        alpha_threshold = alpha_threshold_for_settings(
            getattr(scene, "locoland_vid_export", None)
        )
    alpha_threshold = max(0, min(255, int(alpha_threshold)))
    if scene.camera is None:
        raise RuntimeError("No active camera for VID-Z Position capture")

    owns_tmpdir = not bool(temp_dir)
    tmpdir = tempfile.mkdtemp(prefix="locoland_vid_position_") if owns_tmpdir else os.path.abspath(temp_dir)
    os.makedirs(tmpdir, exist_ok=True)
    safe_token = "".join(ch if ch.isalnum() or ch in "_-" else "_" for ch in str(token or "capture"))
    session = {
        "scene": scene,
        "view_layer": view_layer,
        "tmpdir": tmpdir,
        "owns_tmpdir": owns_tmpdir,
        "prefix": f"position_{safe_token}_",
        "color_prefix": f"premultiplied_color_{safe_token}_",
        "cleaned": False,
        "image": None,
        "tree": None,
        "temporary_tree": None,
        "original_compositor_tree": None,
        "old_use_nodes": None,
        "render_layer_node": None,
        "output_node": None,
        "color_output_node": None,
        "added_links": [],
        "added_nodes": [],
        "added_interface_sockets": [],
        "old_pass_position": getattr(view_layer, "use_pass_position", None),
        "old_pass_z": getattr(view_layer, "use_pass_z", None),
        "old_alpha_threshold": getattr(view_layer, "pass_alpha_threshold", None),
        "alpha_threshold_byte": alpha_threshold,
        "old_use_compositing": getattr(scene.render, "use_compositing", None),
    }

    try:
        view_layer.use_pass_position = True
        view_layer.use_pass_z = True
        # Match the selected export preset exactly: Object with Z is cutout
        # (>127), while Transparent Object preserves every non-zero alpha (>0).
        view_layer.pass_alpha_threshold = alpha_threshold_pass_value(alpha_threshold)
        scene.render.use_compositing = True
        try:
            view_layer.update()
        except Exception:
            pass

        tree, temporary_tree, old_use_nodes, original_compositor_tree = _get_or_create_compositor_tree(bpy, scene)
        session["tree"] = tree
        session["temporary_tree"] = temporary_tree
        session["original_compositor_tree"] = original_compositor_tree
        session["old_use_nodes"] = old_use_nodes
        if hasattr(tree, "interface"):
            _ensure_group_image_passthrough(tree, session)

        render_layer_node = tree.nodes.new(type="CompositorNodeRLayers")
        session["render_layer_node"] = render_layer_node
        try:
            render_layer_node.scene = scene
        except Exception:
            pass
        try:
            render_layer_node.layer = view_layer.name
        except Exception:
            pass
        try:
            render_layer_node.update()
        except Exception:
            pass

        # The compositor extracts the raw world Position.Z and places it in
        # the blue channel of an RGBA EXR; camera Depth is stored in red.
        # Keep Position.Z unclamped here so NaN/Inf and negative values remain
        # detectable during Python validation instead of being hidden by a
        # compositor MAXIMUM node.
        # Blender 5.0+ moved common vector/math nodes out of the compositor-
        # specific namespace. These shared ShaderNode classes are valid inside
        # CompositorNodeTree and replace the removed CompositorNodeSeparateXYZ
        # and CompositorNodeMath identifiers.
        separate_node = tree.nodes.new(type="ShaderNodeSeparateXYZ")
        session["added_nodes"].append(separate_node)
        separate_node.label = "World Position XYZ"
        # Combine Color remains a compositor-specific image node. It packs the
        # scalar depth into the blue channel of an RGBA OpenEXR output.
        combine_node = tree.nodes.new(type="CompositorNodeCombineColor")
        session["added_nodes"].append(combine_node)
        combine_node.mode = "RGB"
        for input_name, value in (("Red", 0.0), ("Green", 0.0), ("Blue", 0.0)):
            socket = combine_node.inputs.get(input_name)
            if socket is not None:
                socket.default_value = value
        alpha_socket = combine_node.inputs.get("Alpha")
        if alpha_socket is not None:
            alpha_socket.default_value = 1.0

        output_node = tree.nodes.new(type="CompositorNodeOutputFile")
        session["output_node"] = output_node
        output_node.name = "Locoland VID Position Output"
        output_node.label = "Locoland VID Position Z (EXR)"
        target_socket = _configure_file_output_node(
            output_node, tmpdir, session["prefix"]
        )
        _configure_exr_rgba_output(output_node)

        position_socket = render_layer_node.outputs.get("Position")
        depth_socket = render_layer_node.outputs.get("Depth")
        if position_socket is None or depth_socket is None:
            available = ", ".join(socket.name for socket in render_layer_node.outputs)
            missing = []
            if position_socket is None:
                missing.append("Position")
            if depth_socket is None:
                missing.append("Depth")
            raise RuntimeError(
                "Render Layers node has no " + " and ".join(missing)
                + " output after enabling the passes; available outputs: " + available
            )
        z_socket = separate_node.outputs.get("Z")
        red_socket = combine_node.inputs.get("Red")
        blue_socket = combine_node.inputs.get("Blue")
        combine_output = combine_node.outputs[0] if len(combine_node.outputs) else None
        if z_socket is None or red_socket is None or blue_socket is None or combine_output is None:
            raise RuntimeError("Could not build the Position/Depth compositor channel graph")
        vector_input = separate_node.inputs.get("Vector")
        if vector_input is None:
            vector_input = separate_node.inputs[0]
        session["added_links"].append(
            tree.links.new(position_socket, vector_input)
        )
        session["added_links"].append(
            tree.links.new(depth_socket, red_socket)
        )
        session["added_links"].append(
            tree.links.new(z_socket, blue_socket)
        )
        session["added_links"].append(
            tree.links.new(combine_output, target_socket)
        )

        # Exporter readback gets a dedicated RGBA image output. The source
        # compositor output is not rewired; premultiplied RGB is converted to
        # straight RGB in the EXR pixel-buffer reader.
        _add_color_file_output(
            tree, session, tmpdir, session["color_prefix"]
        )

        try:
            context.view_layer.update()
        except Exception:
            pass
        return session
    except Exception:
        cancel_position_pass_capture(session)
        raise


def _cleanup_position_pass_capture(session: dict) -> None:
    """Restore all compositor and View Layer state owned by a Position session."""
    if not session or session.get("cleaned"):
        return
    session["cleaned"] = True
    import bpy

    image = session.get("image")
    if image is not None:
        try:
            bpy.data.images.remove(image)
        except Exception:
            pass

    tree = session.get("tree")
    if tree is not None:
        for link in reversed(session.get("added_links", [])):
            try:
                tree.links.remove(link)
            except Exception:
                pass
        nodes_to_remove = list(session.get("added_nodes", []))
        nodes_to_remove.extend((
            session.get("output_node"),
            session.get("color_output_node"),
            session.get("render_layer_node"),
        ))
        for node in reversed(nodes_to_remove):
            if node is not None:
                try:
                    tree.nodes.remove(node)
                except Exception:
                    pass
        interface = getattr(tree, "interface", None)
        if interface is not None:
            for item in reversed(session.get("added_interface_sockets", [])):
                try:
                    interface.remove(item)
                except Exception:
                    pass

    view_layer = session.get("view_layer")
    scene = session.get("scene")
    if view_layer is not None:
        try:
            old = session.get("old_pass_position")
            if old is not None:
                view_layer.use_pass_position = old
            old = session.get("old_pass_z")
            if old is not None:
                view_layer.use_pass_z = old
            old = session.get("old_alpha_threshold")
            if old is not None:
                view_layer.pass_alpha_threshold = old
        except Exception:
            pass
    if scene is not None:
        try:
            old = session.get("old_use_compositing")
            if old is not None:
                scene.render.use_compositing = old
        except Exception:
            pass
        try:
            old = session.get("old_use_nodes")
            if old is not None and hasattr(scene, "use_nodes"):
                scene.use_nodes = old
        except Exception:
            pass
        temporary_tree = session.get("temporary_tree")
        if temporary_tree is not None:
            # Restore the exact original compositor before releasing our copy.
            # This also restores None when the scene had no compositor at all.
            try:
                if hasattr(scene, "compositing_node_group"):
                    scene.compositing_node_group = session.get("original_compositor_tree")
            except Exception:
                pass
            try:
                bpy.data.node_groups.remove(temporary_tree, do_unlink=True)
            except TypeError:
                try:
                    bpy.data.node_groups.remove(temporary_tree)
                except Exception:
                    pass
            except Exception:
                pass

    if session.get("owns_tmpdir", True):
        shutil.rmtree(session.get("tmpdir", ""), ignore_errors=True)
    try:
        if view_layer is not None:
            view_layer.update()
    except Exception:
        pass


def cancel_position_pass_capture(session: dict) -> None:
    """Release an unused or cancelled Position pass session."""
    _cleanup_position_pass_capture(session)


def finish_position_pass_capture(
    context,
    session: dict,
    source_rgba: bytes | bytearray | None,
) -> ZCaptureResult:
    """Read the Position EXR produced alongside color and convert it to VID words."""
    import bpy

    scene = context.scene
    width, height = _expected_render_size(scene)
    if source_rgba is None or len(source_rgba) < width * height * 4:
        cancel_position_pass_capture(session)
        raise RuntimeError("VID-Z Position capture requires the source RGBA visibility mask")

    try:
        exr_path = _find_position_output_file(session["tmpdir"], session["prefix"])
        image = bpy.data.images.load(exr_path, check_existing=False)
        session["image"] = image
        image_width, image_height = int(image.size[0]), int(image.size[1])
        if (image_width, image_height) != (width, height):
            raise RuntimeError(
                f"Position pass size mismatch: got {image_width}x{image_height}, "
                f"expected {width}x{height}"
            )
        world_z_values, camera_depth_values = _position_exr_pixels_top_to_bottom(
            image, width, height
        )

        visible = bytearray(width * height)
        for index in range(width * height):
            if _source_alpha_visible(
                source_rgba, index,
                int(session.get("alpha_threshold_byte", alpha_threshold_for_settings(
                    getattr(scene, "locoland_vid_export", None)
                ))),
            ):
                visible[index] = 1
        if not any(visible):
            raise RuntimeError("The rendered sprite has no visible pixels for VID-Z capture")

        camera = scene.camera
        if camera is None:
            raise RuntimeError("No active camera after Position pass render")
        pixels_per_world_z = _camera_world_z_to_screen_scale(scene, camera, height)
        depths = [float("nan")] * (width * height)
        valid_samples = bytearray(width * height)
        valid_depths = []
        invalid_visible_count = 0
        clip_end = float(getattr(camera.data, "clip_end", 0.0))
        max_camera_depth = clip_end * 1.001 if math.isfinite(clip_end) and clip_end > 0.0 else float("inf")
        for index, world_z in enumerate(world_z_values):
            if not visible[index]:
                continue
            camera_depth = float(camera_depth_values[index])
            has_surface = (
                math.isfinite(camera_depth)
                and camera_depth > 0.0
                and camera_depth <= max_camera_depth
            )
            if not has_surface or not math.isfinite(world_z):
                invalid_visible_count += 1
                continue
            # The independent camera Depth pass distinguishes a real surface
            # at world Z=0 from the zero-valued Position background. Do not infer
            # validity from world_z alone: both cases can numerically be zero.
            # Preserve signed world heights. The VID shadow-point fields are
            # signed shorts, and the packed Z word uses an offset of 128; a
            # point below world Z=0 must not collapse to Z=0.
            projected_height = float(world_z) * pixels_per_world_z
            depths[index] = projected_height
            valid_samples[index] = 1
            valid_depths.append(projected_height)

        if not valid_depths:
            raise RuntimeError(
                "Position/Depth passes contained no valid surface samples on visible pixels. "
                "Check the render engine and the material alpha threshold."
            )

        average_depth = sum(valid_depths) / len(valid_depths)

        # Keep two independent buffers. Inline VID-Z historically expects a
        # value for every Combined-visible pixel, so its legacy edge/fallback
        # filling is retained. Shadow geometry must be stricter: only a pixel
        # with an actual Depth hit and a finite Position.Z may contribute a
        # contour vertex. Never inject an average/fabricated height into this
        # second buffer, because a single false vertex can create a long shadow
        # triangle in the game's extrusion pass.
        inline_depths = list(depths)
        nearest_count, fallback_count = _fill_missing_depths_nearest(
            width, height, visible, inline_depths, valid_samples,
            average_depth, max_radius=8
        )

        z_words = bytearray(width * height * 2)
        shadow_z_words = bytearray(width * height * 2)
        min_word = 65535
        max_word = 0
        written = 0
        shadow_written = 0
        for index, is_visible in enumerate(visible):
            if not is_visible:
                continue

            inline_value = inline_depths[index]
            if not math.isfinite(inline_value):
                inline_value = average_depth
            inline_word = _pack_zword_from_depth(inline_value)
            z_words[index * 2] = inline_word & 0xFF
            z_words[index * 2 + 1] = (inline_word >> 8) & 0xFF
            min_word = min(min_word, inline_word)
            max_word = max(max_word, inline_word)
            written += 1

            # This word is deliberately left at zero unless both independent
            # render passes confirm a surface and Position.Z is finite. A real
            # surface at world Z=0 remains valid (and packs to word 1024).
            if (
                valid_samples[index]
                and math.isfinite(depths[index])
            ):
                shadow_word = _pack_zword_from_depth(depths[index])
                shadow_z_words[index * 2] = shadow_word & 0xFF
                shadow_z_words[index * 2 + 1] = (shadow_word >> 8) & 0xFF
                shadow_written += 1

        if not written:
            raise RuntimeError("No valid VID-Z samples could be serialized")
        if not shadow_written:
            raise RuntimeError(
                "Position/Depth passes produced no valid shadow samples. "
                "Check the render engine and material alpha threshold."
            )

        warnings = []
        if invalid_visible_count:
            warnings.append(
                f"Position/Depth passes had no valid sample for {invalid_visible_count} Combined-visible pixel(s). "
                "These pixels were excluded from VID shadow geometry rather than assigned a fabricated height."
            )
        if nearest_count:
            warnings.append(
                f"Inline VID-Z edge cleanup filled {nearest_count} pixel(s) from neighbouring samples; "
                "these replacements were not used for VID shadow points."
            )
        if fallback_count:
            warnings.append(
                f"Inline VID-Z filled {fallback_count} unresolved pixel(s) with average projected height; "
                "these replacements were not used for VID shadow points."
            )
        if min_word == max_word:
            warnings.append("VID-Z Position data is flat over visible pixels; check object world Z coordinates.")

        return ZCaptureResult(
            width=width,
            height=height,
            z_words=z_words,
            shadow_z_words=shadow_z_words,
            warnings=warnings,
            near=float(getattr(camera.data, "clip_start", 0.0)),
            far=float(getattr(camera.data, "clip_end", 0.0)),
            min_z_word=min_word if written else 0,
            max_z_word=max_word if written else 0,
            method="cycles-world-position-and-depth-pass-validated-shadow-mask",
            world_z_values=[
                float(world_z_values[index]) if valid_samples[index] else float("nan")
                for index in range(width * height)
            ],
            valid_samples=bytearray(valid_samples),
        )
    finally:
        _cleanup_position_pass_capture(session)


def capture_z_words_for_current_view(
    context,
    vid_output_path: str,
    index: int,
    source_rgba: bytes | bytearray | None = None,
) -> ZCaptureResult:
    """Compatibility helper: render only the Position data pass when called alone.

    Export operators use begin/finish_position_pass_capture around the color
    render, so they do not pay for this fallback render.
    """
    session = begin_position_pass_capture(context)
    old_display = None
    try:
        old_display = begin_visual_render(context, "VID-Z Position pass")
        render_with_ui_feedback(context, write_still=False, label="VID-Z Position pass")
        return finish_position_pass_capture(context, session, source_rgba)
    except Exception:
        cancel_position_pass_capture(session)
        raise
    finally:
        if old_display is not None:
            restore_render_display(context, old_display)
