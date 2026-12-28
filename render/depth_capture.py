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


@dataclass
class ZCaptureResult:
    """Result and diagnostics for one frame's inline depth words."""

    width: int
    height: int
    z_words: bytearray
    warnings: list[str] = field(default_factory=list)
    near: float = 0.0
    far: float = 0.0
    min_z_word: int = 0
    max_z_word: int = 0
    method: str = "cycles-world-position-pass"


def _pack_zword_from_depth(depth_pixels: float) -> int:
    """Pack projected world height in pixels using the legacy VID-Z scale."""
    if not math.isfinite(depth_pixels):
        return 0
    value = max(0.0, float(depth_pixels))
    return max(0, min(65535, int(math.floor(value * 8.0 + 1024.0))))


def _source_alpha_visible(source_rgba: bytes | bytearray | None, pixel_index: int, threshold: int = 8) -> bool:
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
    fallback_depth: float,
    max_radius: int = 4,
) -> tuple[int, int]:
    """Fill visible edge pixels where the non-antialiased Position pass has no sample."""
    total = min(width * height, len(depths), len(visible))
    valid = [False] * total
    for i in range(total):
        value = float(depths[i])
        # Zero is a valid height on the world ground plane.
        valid[i] = bool(visible[i]) and math.isfinite(value) and value >= 0.0

    nearest_count = 0
    fallback_count = 0
    for i in range(total):
        if not visible[i] or valid[i]:
            continue
        x = i % width
        y = i // width
        chosen = None
        for radius in range(1, max(1, int(max_radius)) + 1):
            samples = []
            for yy in range(max(0, y - radius), min(height - 1, y + radius) + 1):
                for xx in range(max(0, x - radius), min(width - 1, x + radius) + 1):
                    if max(abs(xx - x), abs(yy - y)) != radius:
                        continue
                    ni = yy * width + xx
                    if ni < total and valid[ni]:
                        samples.append(float(depths[ni]))
            if samples:
                chosen = sum(samples) / len(samples)
                nearest_count += 1
                break
        if chosen is None:
            chosen = max(0.0, float(fallback_depth))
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
    # items. A color socket stores the compositor's clamped Position.Z in the
    # blue channel of a conventional RGBA EXR, which Blender can load directly.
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


def _position_exr_pixels_top_to_bottom(image, width: int, height: int) -> list[float]:
    """Read clamped world-Z from the compositor-packed EXR blue channel."""
    pixels = list(image.pixels[:])
    expected = width * height * 4
    if len(pixels) < expected:
        raise RuntimeError(
            f"Position pass EXR buffer is too short: got {len(pixels)}, expected {expected}"
        )

    out = [0.0] * (width * height)
    for y in range(height):
        source_y = height - 1 - y  # Blender Image pixels are bottom-to-top.
        for x in range(width):
            index = (source_y * width + x) * 4
            out[y * width + x] = float(pixels[index + 2])
    return out


def begin_position_pass_capture(
    context,
    *,
    temp_dir: str | None = None,
    token: str | None = None,
) -> dict:
    """Attach a temporary Position output to the upcoming color render.

    The Position pass is written in the *same render* used for color. This avoids
    CPU ray-casting and avoids a second render for each animation frame or view.
    """
    import bpy

    scene = context.scene
    view_layer = context.view_layer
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
        "old_alpha_threshold": getattr(view_layer, "pass_alpha_threshold", None),
        "old_use_compositing": getattr(scene.render, "use_compositing", None),
    }

    try:
        view_layer.use_pass_position = True
        # Position is written only for surfaces with opacity >= 0.5. More
        # transparent surfaces are skipped until a sufficiently opaque surface
        # is found; fully transparent surfaces therefore do not contribute Z.
        view_layer.pass_alpha_threshold = 0.5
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

        # The compositor extracts world Position.Z, clamps it to max(Z, 0),
        # and places that scalar in the blue channel of a normal RGBA EXR.
        # This avoids multilayer-vector EXR readback ambiguity and makes the
        # required depth transformation explicit in the compositor graph.
        # Blender 5.0+ moved common vector/math nodes out of the compositor-
        # specific namespace. These shared ShaderNode classes are valid inside
        # CompositorNodeTree and replace the removed CompositorNodeSeparateXYZ
        # and CompositorNodeMath identifiers.
        separate_node = tree.nodes.new(type="ShaderNodeSeparateXYZ")
        session["added_nodes"].append(separate_node)
        separate_node.label = "World Position XYZ"
        maximum_node = tree.nodes.new(type="ShaderNodeMath")
        session["added_nodes"].append(maximum_node)
        maximum_node.operation = "MAXIMUM"
        maximum_node.inputs[1].default_value = 0.0
        maximum_node.label = "max(Z, 0)"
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
        if position_socket is None:
            available = ", ".join(socket.name for socket in render_layer_node.outputs)
            raise RuntimeError(
                "Render Layers node has no Position output after enabling the pass; "
                f"available outputs: {available}"
            )
        z_socket = separate_node.outputs.get("Z")
        blue_socket = combine_node.inputs.get("Blue")
        combine_output = combine_node.outputs[0] if len(combine_node.outputs) else None
        if z_socket is None or blue_socket is None or combine_output is None:
            raise RuntimeError("Could not build the Position Z compositor channel graph")
        vector_input = separate_node.inputs.get("Vector")
        if vector_input is None:
            vector_input = separate_node.inputs[0]
        session["added_links"].append(
            tree.links.new(position_socket, vector_input)
        )
        session["added_links"].append(
            tree.links.new(z_socket, maximum_node.inputs[0])
        )
        session["added_links"].append(
            tree.links.new(maximum_node.outputs[0], blue_socket)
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
        world_z_values = _position_exr_pixels_top_to_bottom(image, width, height)

        visible = bytearray(width * height)
        for index in range(width * height):
            if _source_alpha_visible(source_rgba, index):
                visible[index] = 1
        if not any(visible):
            raise RuntimeError("The rendered sprite has no visible pixels for VID-Z capture")

        camera = scene.camera
        if camera is None:
            raise RuntimeError("No active camera after Position pass render")
        pixels_per_world_z = _camera_world_z_to_screen_scale(scene, camera, height)
        depths = [0.0] * (width * height)
        valid_depths = []
        invalid_visible_count = 0
        for index, world_z in enumerate(world_z_values):
            if not visible[index]:
                continue
            if not math.isfinite(world_z):
                invalid_visible_count += 1
                continue
            # The VID ground plane is world Z = 0. Negative heights clamp to it.
            world_height = max(float(world_z), 0.0)
            projected_height = world_height * pixels_per_world_z
            depths[index] = projected_height
            valid_depths.append(projected_height)

        if not valid_depths:
            raise RuntimeError("Position pass contained no finite world-Z samples on visible pixels")

        average_depth = sum(valid_depths) / len(valid_depths)
        nearest_count, fallback_count = _fill_missing_depths_nearest(
            width, height, visible, depths, average_depth, max_radius=4
        )

        z_words = bytearray(width * height * 2)
        min_word = 65535
        max_word = 0
        written = 0
        for index, is_visible in enumerate(visible):
            if not is_visible:
                continue
            value = depths[index]
            if not math.isfinite(value) or value < 0.0:
                value = average_depth
            word = _pack_zword_from_depth(value)
            z_words[index * 2] = word & 0xFF
            z_words[index * 2 + 1] = (word >> 8) & 0xFF
            min_word = min(min_word, word)
            max_word = max(max_word, word)
            written += 1

        warnings = []
        if nearest_count:
            warnings.append(
                f"Position pass edge cleanup filled {nearest_count} visible pixel(s) from neighbouring samples."
            )
        if fallback_count:
            warnings.append(
                f"Position pass filled {fallback_count} visible pixel(s) with average projected height."
            )
        if invalid_visible_count:
            warnings.append(
                f"Position pass contained {invalid_visible_count} non-finite visible sample(s); edge cleanup was applied."
            )
        if min_word == max_word:
            warnings.append("VID-Z Position data is flat over visible pixels; check object world Z coordinates.")

        return ZCaptureResult(
            width=width,
            height=height,
            z_words=z_words,
            warnings=warnings,
            near=float(getattr(camera.data, "clip_start", 0.0)),
            far=float(getattr(camera.data, "clip_end", 0.0)),
            min_z_word=min_word if written else 0,
            max_z_word=max_word if written else 0,
            method="cycles-world-position-pass",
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
