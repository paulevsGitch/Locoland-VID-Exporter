# SPDX-License-Identifier: MIT
"""Camera, compact lighting rig and export-object utilities for Locoland VID exports."""
from __future__ import annotations

import math

# Existing scenes may still contain the historical DummyCameraLight name.
# Only an Empty with that name is migrated; Blender Light objects are never used
# or modified by the camera rig.
CAMERA_PIVOT_NAME = "LocolandCameraPivot"
LEGACY_CAMERA_BACKGROUND_OBJECT_NAME = "Locoland Camera Background"
LEGACY_CAMERA_PIVOT_NAME = "DummyCameraLight"
SUN_LIGHT_NAME = "Locoland Sun"
LEGACY_LIGHT_OBJECT_NAMES = (
    "Camera Light0",
    "Camera Light0.Target",
    "Sky01",
    "AS1VID_FillLight",
    "AS1VID_RimLight",
    "AS1VID_HemisphereBounce",
    "AS1VID_SideBounce",
    "Direct01",
    "Direct01.Target",
    "Dummy Light Example",
)
HELPER_OBJECT_NAMES = {
    CAMERA_PIVOT_NAME,
    LEGACY_CAMERA_PIVOT_NAME,
    "Camera (Game) render",
    "Camera (Game) render.Target",
    "Camera Perspective",
    "Camera Perspective.Target",
    "Direct01",
    "Direct01.Target",
    SUN_LIGHT_NAME,
    *LEGACY_LIGHT_OBJECT_NAMES,
    "LinkDot",
}

RIG_COLLECTION_NAME = "Locoland Export Rig"
LEGACY_RIG_COLLECTION_NAME = "AS1 VID Export Rig"
MODEL_COLLECTION_NAME = "Locoland Export Model"
LEGACY_MODEL_COLLECTION_NAMES = ("AS1 VID Export Model",)
OBJECT_ROOT_NAME = "Locoland_ObjectRoot"
LEGACY_OBJECT_ROOT_NAMES = ("AS1VID_ObjectRoot", "LocolandVID_ObjectRoot")

MAX_TEMPLATE_PIVOT_LOCATION = (0.0, 0.0, 0.0)
MAX_TEMPLATE_CLIP_START = 0.01
MAX_TEMPLATE_CLIP_END = 500.0
LOCOLAND_CAMERA_ORTHO_SCALE = 5.0
_RIG_SYNC_SIGNATURES = {}
_RIG_SYNC_ACTIVE_SCENES = set()

RENDERABLE_MODEL_TYPES = {"MESH", "CURVE", "SURFACE", "META", "FONT"}

def apply_locoland_render_setup(context):
    """Apply export resolution and transparent-film settings."""
    scene = context.scene
    settings = getattr(scene, "locoland_vid_export", None)
    scene.render.resolution_x = int(getattr(settings, "render_width", 120)) if settings is not None else 120
    scene.render.resolution_y = int(getattr(settings, "render_height", 120)) if settings is not None else 120
    scene.render.resolution_percentage = 100
    # Preserve the user's render engine and existing scene configuration.
    scene.render.film_transparent = True
    try:
        scene.render.use_motion_blur = False
    except Exception:
        pass
    return scene

def _collection_tree_contains(root, target) -> bool:
    """Return whether *target* is linked anywhere below a collection root."""
    if root is target:
        return True
    try:
        return any(_collection_tree_contains(child, target) for child in root.children)
    except Exception:
        return False


def _iter_scene_collections(scene):
    """Yield every collection linked below the scene root, without duplicates."""
    seen = set()
    stack = [getattr(scene, "collection", None)]
    while stack:
        collection = stack.pop()
        if collection is None:
            continue
        try:
            pointer = int(collection.as_pointer())
        except Exception:
            pointer = id(collection)
        if pointer in seen:
            continue
        seen.add(pointer)
        yield collection
        try:
            stack.extend(list(collection.children))
        except Exception:
            pass


def _find_scene_collection(scene, name):
    """Find an exactly named collection that is actually linked to *scene*."""
    return next((collection for collection in _iter_scene_collections(scene)
                 if getattr(collection, "name", None) == name), None)


def _find_scene_object(scene, name, *, expected_type=None):
    """Find a rig object by name in this scene, never in another scene."""
    objects = getattr(scene, "objects", None)
    obj = None
    try:
        obj = objects.get(name)
    except Exception:
        try:
            obj = next((candidate for candidate in objects if candidate.name == name), None)
        except Exception:
            obj = None
    if obj is not None and expected_type and getattr(obj, "type", None) != expected_type:
        obj = None
    return obj


def scene_has_locoland_rig(scene) -> bool:
    """Check setup state by a Locoland (or legacy) rig linked into this scene."""
    if scene is None:
        return False
    names = {RIG_COLLECTION_NAME, LEGACY_RIG_COLLECTION_NAME}
    return any(getattr(collection, "name", None) in names
               for collection in _iter_scene_collections(scene))


def _ensure_collection(context, name="Locoland Export"):
    """Find or create a collection and make sure it is linked into this scene."""
    import bpy
    coll = bpy.data.collections.get(name)
    if coll is None and name == RIG_COLLECTION_NAME:
        legacy = bpy.data.collections.get(LEGACY_RIG_COLLECTION_NAME)
        if legacy is not None:
            legacy.name = RIG_COLLECTION_NAME
            coll = legacy
    if coll is None:
        coll = bpy.data.collections.new(name)
    if not _collection_tree_contains(context.scene.collection, coll):
        try:
            context.scene.collection.children.link(coll)
        except RuntimeError:
            pass
    return coll

def _link_to_collection(obj, coll):
    if obj.name not in {o.name for o in coll.objects}:
        try:
            coll.objects.link(obj)
        except RuntimeError:
            pass
    # Keep objects out of legacy AS1/Sigma helper collections to avoid duplicate control rigs.
    for c in list(obj.users_collection):
        if c != coll and (c.name.startswith("AS1 VID Export") or c.name.startswith("SigmaVID")):
            try:
                c.objects.unlink(obj)
            except RuntimeError:
                pass

def _look_at_local_point(obj, point):
    from mathutils import Vector
    direction = Vector(point) - obj.location
    obj.rotation_euler = direction.to_track_quat("-Z", "Y").to_euler()

def camera_config_from_settings(settings=None) -> dict:
    """Return the one Locoland camera configuration, with optional user offsets."""
    distance = max(0.01, float(getattr(settings, "camera_distance", 64.9448))) if settings is not None else 64.9448
    height = float(getattr(settings, "camera_height", 76.0406)) if settings is not None else 76.0406
    target_z = float(getattr(settings, "camera_target_z", 0.0)) if settings is not None else 0.0
    ortho = max(0.01, float(getattr(settings, "camera_ortho_scale", LOCOLAND_CAMERA_ORTHO_SCALE))) if settings is not None else LOCOLAND_CAMERA_ORTHO_SCALE
    yaw_deg = float(getattr(settings, "camera_yaw_offset_deg", 0.0)) if settings is not None else 0.0
    shift_x = float(getattr(settings, "camera_shift_x", 0.0)) if settings is not None else 0.0
    shift_y = float(getattr(settings, "camera_shift_y", 0.0)) if settings is not None else 0.0
    return {
        "profile": "CUSTOM",
        "label": "Locoland Camera",
        "camera_location": (0.0, -distance, height),
        "target_location": (0.0, 0.0, target_z),
        "ortho_scale": ortho,
        "camera_shift": (shift_x, shift_y),
        "pivot_rotation": (0.0, 0.0, math.radians(yaw_deg)),
    }

DEFAULT_CAMERA_SETTINGS = {
    "camera_height": 76.0406,
    "camera_distance": 64.9448,
    "camera_target_z": 0.0,
    "camera_ortho_scale": 5.0,
    "camera_shift_x": 0.0,
    "camera_shift_y": 0.0,
    "camera_yaw_offset_deg": 0.0,
}
DEFAULT_SUN_SETTINGS = {
    # Direction from the sprite toward the Sun. Aiming at the pivot origin makes
    # the Sun rays travel in the opposite direction, from the left/viewer side.
    "lighting_direct_location": (-0.49, -0.35, 0.80),
    "lighting_direct_target": (0.0, 0.0, 0.0),
    "lighting_direct_energy": 5.0,
    "lighting_direct_angle": math.radians(2.5),
    "lighting_direct_shadow": True,
}


def _ensure_locoland_world(scene):
    """Configure the neutral Locoland world ambience without changing other nodes."""
    import bpy
    world = scene.world
    if world is None:
        world = bpy.data.worlds.new("Locoland World")
        scene.world = world
    world.color = (0.55, 0.60, 0.70)
    world.use_nodes = True
    tree = world.node_tree
    nodes = tree.nodes
    background = next((node for node in nodes if node.type == "BACKGROUND"), None)
    if background is None:
        background = nodes.new("ShaderNodeBackground")
    world_outputs = [node for node in nodes if node.type == "OUTPUT_WORLD"]
    output = next(
        (node for node in world_outputs if bool(getattr(node, "is_active_output", False))),
        world_outputs[0] if world_outputs else None,
    )
    if output is None:
        output = nodes.new("ShaderNodeOutputWorld")
    try:
        for candidate in world_outputs:
            candidate.is_active_output = candidate == output
        output.is_active_output = True
    except Exception:
        pass
    color_socket = background.inputs.get("Color")
    if color_socket is not None:
        # The world color is a fixed export-scene requirement; remove any existing
        # link to the Background color input so the configured value is effective.
        for link in list(tree.links):
            if link.to_node == background and link.to_socket == color_socket:
                tree.links.remove(link)
        color_socket.default_value = (0.55, 0.60, 0.70, 1.0)
    strength_socket = background.inputs.get("Strength")
    if strength_socket is not None:
        strength_socket.default_value = 0.25
    surface = output.inputs.get("Surface")
    if surface is not None:
        # Setup Scene must guarantee that the requested Locoland world
        # ambience is the actual World output, even in files that already
        # had a custom World shader connected.
        for link in list(tree.links):
            if link.to_node == output and link.to_socket == surface:
                tree.links.remove(link)
        tree.links.new(background.outputs.get("Background"), surface)
    return world


def _switch_active_view_to_camera(context) -> None:
    """Switch the invoking 3D View area to the newly configured active camera."""
    area = getattr(context, "area", None)
    if area is None or getattr(area, "type", None) != "VIEW_3D":
        return
    space = getattr(area.spaces, "active", None)
    region_3d = getattr(space, "region_3d", None)
    if region_3d is not None:
        region_3d.view_perspective = "CAMERA"


def setup_locoland_scene(context) -> dict:
    """Apply the standard render/world settings and create the camera + Sun rig."""
    scene = context.scene
    if scene_has_locoland_rig(scene):
        raise RuntimeError("Locoland Export Rig already exists in this scene")

    # Scene-level render settings are intentionally set only by Setup Scene.
    scene.render.engine = "CYCLES"
    # Keep both the generic render filter and Cycles pixel filter crisp for
    # low-resolution game sprites. Cycles uses ``filter_width`` (in pixels).
    scene.render.filter_size = 0.25
    scene.render.film_transparent = True
    scene.view_settings.view_transform = "Standard"
    cycles = getattr(scene, "cycles", None)
    if cycles is None:
        raise RuntimeError("Cycles settings are unavailable in this Blender build")
    cycles.device = "GPU"
    cycles.filter_width = 0.25
    cycles.samples = 64
    cycles.preview_samples = 16
    cycles.use_denoising = False
    cycles.use_preview_denoising = False
    _ensure_locoland_world(scene)
    apply_locoland_render_setup(context)

    settings = getattr(scene, "locoland_vid_export", None)
    previous_rig = None
    try:
        import bpy
        previous_rig = bpy.data.collections.get(RIG_COLLECTION_NAME)
        if previous_rig is None:
            previous_rig = bpy.data.collections.get(LEGACY_RIG_COLLECTION_NAME)
        camera_info = apply_locoland_camera_rig(context)
        apply_locoland_lighting(context)
        if settings is not None:
            try:
                apply_camera_background(context, getattr(settings, "camera_background_image", None))
            except Exception:
                # A missing optional background image must not abort scene setup.
                pass
        _switch_active_view_to_camera(context)
        return {"camera": camera_info, "rig_collection": RIG_COLLECTION_NAME}
    except Exception:
        # If this command created a brand-new rig and failed halfway, remove only
        # that partial collection so Setup Scene remains available in the UI.
        try:
            import bpy
            if previous_rig is None:
                partial = bpy.data.collections.get(RIG_COLLECTION_NAME)
                if partial is not None:
                    for obj in list(partial.objects):
                        bpy.data.objects.remove(obj, do_unlink=True)
                    bpy.data.collections.remove(partial)
        except Exception:
            pass
        raise


def get_camera_pivot(*, create_missing: bool = False, collection=None, scene=None):
    """Return the camera-rotation Empty, migrating the legacy name if needed.

    A legacy object named ``DummyCameraLight`` is reused only when it is a
    Blender Empty. Objects of type LIGHT are deliberately ignored and never
    reconfigured by the exporter.
    """
    import bpy

    pivot = _find_scene_object(scene, CAMERA_PIVOT_NAME, expected_type="EMPTY") if scene is not None else bpy.data.objects.get(CAMERA_PIVOT_NAME)
    if pivot is not None and getattr(pivot, "type", None) != "EMPTY":
        # Avoid creating a new duplicate on every call when a user object
        # happens to occupy the preferred name.
        pivot = next(
            (obj for obj in (scene.objects if scene is not None else bpy.data.objects)
             if obj.name.startswith(CAMERA_PIVOT_NAME + ".")
             and getattr(obj, "type", None) == "EMPTY"),
            None,
        )

    if pivot is None:
        legacy = _find_scene_object(scene, LEGACY_CAMERA_PIVOT_NAME, expected_type="EMPTY") if scene is not None else bpy.data.objects.get(LEGACY_CAMERA_PIVOT_NAME)
        if legacy is not None and getattr(legacy, "type", None) == "EMPTY":
            legacy.name = CAMERA_PIVOT_NAME
            pivot = legacy

    if pivot is None and create_missing:
        pivot = bpy.data.objects.new(CAMERA_PIVOT_NAME, None)
        pivot.empty_display_type = "ARROWS"
        pivot.empty_display_size = 1.0

    if pivot is not None and collection is not None:
        _link_to_collection(pivot, collection)
    return pivot


def apply_locoland_camera_rig(context, *, create_missing: bool = True) -> dict:
    """Apply the selected Max2011 camera calibration to the helper rig.

    This is render-camera calibration only. It never rotates/scales imported
    models and never changes the VID writer, ZBuffer or material streams.
    Direction export rotates a dedicated camera-pivot Empty from the
    calibrated base, matching the original 8/16/32 direction macros.
    """
    import bpy
    scene = context.scene
    settings = getattr(scene, "locoland_vid_export", None)
    cfg = camera_config_from_settings(settings)
    rig_col = _ensure_collection(context, RIG_COLLECTION_NAME)

    pivot = get_camera_pivot(create_missing=create_missing, collection=rig_col, scene=scene)
    if pivot is None:
        raise RuntimeError("Locoland camera pivot not found")
    pivot.parent = None
    try:
        pivot.rotation_mode = "XYZ"
    except Exception:
        pass
    pivot.location = MAX_TEMPLATE_PIVOT_LOCATION
    pivot.rotation_euler = cfg["pivot_rotation"]
    pivot.scale = (1.0, 1.0, 1.0)

    target = _find_scene_object(scene, "Camera (Game) render.Target")
    if target is None and create_missing:
        target = bpy.data.objects.new("Camera (Game) render.Target", None)
        target.empty_display_type = "PLAIN_AXES"
        target.empty_display_size = 0.45
        rig_col.objects.link(target)
    if target is None:
        raise RuntimeError("Camera (Game) render.Target not found")
    _link_to_collection(target, rig_col)
    target.parent = pivot
    target.location = cfg["target_location"]
    target.rotation_euler = (0.0, 0.0, 0.0)
    target.scale = (1.0, 1.0, 1.0)

    cam = _find_scene_object(scene, "Camera (Game) render")
    if cam is None and create_missing:
        cam_data = bpy.data.cameras.new("Camera (Game) render")
        cam = bpy.data.objects.new("Camera (Game) render", cam_data)
        rig_col.objects.link(cam)
    if cam is None:
        raise RuntimeError("Camera (Game) render not found")
    _link_to_collection(cam, rig_col)
    cam.parent = pivot
    cam.location = cfg["camera_location"]
    _look_at_local_point(cam, cfg["target_location"])
    cam.scale = (1.0, 1.0, 1.0)
    cam.data.type = "ORTHO"
    cam.data.ortho_scale = max(0.01, float(cfg["ortho_scale"]))
    shift = cfg.get("camera_shift", (0.0, 0.0))
    cam.data.shift_x = float(shift[0])
    cam.data.shift_y = float(shift[1])
    cam.data.clip_start = MAX_TEMPLATE_CLIP_START
    cam.data.clip_end = MAX_TEMPLATE_CLIP_END
    scene.camera = cam
    context.view_layer.update()
    remember_locoland_rig_sync_snapshot(scene)
    return {
        "profile": "CUSTOM",
        "label": cfg.get("label", "Max2011 Camera"),
        "camera_location": tuple(float(v) for v in cfg["camera_location"]),
        "target_location": tuple(float(v) for v in cfg["target_location"]),
        "ortho_scale": float(cfg["ortho_scale"]),
        "shift": tuple(float(v) for v in cfg.get("camera_shift", (0.0, 0.0))),
        "yaw_deg": math.degrees(float(cfg.get("pivot_rotation", (0.0, 0.0, 0.0))[2])),
    }


def _camera_background_is_managed(background, camera_data=None) -> bool:
    """Return whether a CameraBackgroundImage belongs to this add-on."""
    try:
        if bool(background.get("locoland_exporter_reference", False)):
            return True
    except Exception:
        pass
    # Fallback for Blender builds where CameraBackgroundImage custom ID
    # properties are unavailable: the owning Camera datablock stores the image
    # name used by the exporter.
    try:
        stored_name = str(camera_data.get("locoland_background_image_name", ""))
        return bool(stored_name and background.image and background.image.name == stored_name)
    except Exception:
        return False


def _remove_legacy_camera_background_plane() -> None:
    """Remove the experimental renderable plane created by pre-release builds."""
    import bpy
    obj = bpy.data.objects.get(LEGACY_CAMERA_BACKGROUND_OBJECT_NAME)
    if obj is None or getattr(obj, "type", None) != "MESH":
        return
    mesh = getattr(obj, "data", None)
    materials = list(getattr(mesh, "materials", []) or []) if mesh else []
    bpy.data.objects.remove(obj, do_unlink=True)
    if mesh is not None and getattr(mesh, "users", 0) == 0:
        try:
            bpy.data.meshes.remove(mesh)
        except Exception:
            pass
    for material in materials:
        if material is not None and getattr(material, "users", 0) == 0:
            try:
                bpy.data.materials.remove(material)
            except Exception:
                pass


def _background_scale_driver(camera_data, scene, image, background_index: int) -> None:
    """Drive native camera-reference scale with image_y / resolution_y."""
    path = f"background_images[{int(background_index)}].scale"
    try:
        camera_data.driver_remove(path)
    except Exception:
        pass
    fcurve = camera_data.driver_add(path)
    driver = fcurve.driver
    driver.type = "SCRIPTED"

    image_var = driver.variables.new()
    image_var.name = "image_y"
    image_var.type = "SINGLE_PROP"
    image_target = image_var.targets[0]
    try:
        image_target.id_type = "IMAGE"
    except Exception:
        pass
    image_target.id = image
    image_target.data_path = "size[1]"

    render_var = driver.variables.new()
    render_var.name = "resolution_y"
    render_var.type = "SINGLE_PROP"
    render_target = render_var.targets[0]
    try:
        render_target.id_type = "SCENE"
    except Exception:
        pass
    render_target.id = scene
    render_target.data_path = "render.resolution_y"

    driver.expression = "image_y / resolution_y"


def remove_camera_background(context) -> None:
    """Remove only the add-on-owned native camera reference image."""
    camera = getattr(getattr(context, "scene", None), "camera", None)
    camera_data = getattr(camera, "data", None)
    if camera_data is not None and hasattr(camera_data, "background_images"):
        backgrounds = camera_data.background_images
        old_show = None
        try:
            old_show = bool(camera_data.get("locoland_previous_show_background_images", False))
        except Exception:
            pass
        for index in reversed(range(len(backgrounds))):
            background = backgrounds[index]
            if not _camera_background_is_managed(background, camera_data):
                continue
            try:
                camera_data.driver_remove(f"background_images[{index}].scale")
            except Exception:
                pass
            try:
                backgrounds.remove(background)
            except Exception:
                pass
        try:
            if "locoland_background_image_y" in camera_data:
                del camera_data["locoland_background_image_y"]
            if "locoland_background_image_name" in camera_data:
                del camera_data["locoland_background_image_name"]
            if "locoland_previous_show_background_images" in camera_data:
                del camera_data["locoland_previous_show_background_images"]
        except Exception:
            pass
        if len(backgrounds) == 0 and old_show is not None:
            try:
                camera_data.show_background_images = old_show
            except Exception:
                pass
    _remove_legacy_camera_background_plane()


def apply_camera_background(context, image=None):
    """Assign a viewport-only Camera Background Image reference to the active camera.

    This is Blender's native ``CameraBackgroundImage`` feature: the image is
    shown behind the scene in Camera View and is not included in final renders.
    Its opacity is fixed to 1.0 and its scale is driven by image_y / resolution_y.

    Blender 5.3's CameraBackgroundImage API has no interpolation/filter property;
    nearest-neighbour sampling therefore cannot be selected for this native
    reference-image type through the supported Python API.
    """
    scene = context.scene
    camera = getattr(scene, "camera", None)
    if image is None:
        settings = getattr(scene, "locoland_vid_export", None)
        image = getattr(settings, "camera_background_image", None) if settings else None
    if camera is None or getattr(camera, "type", None) != "CAMERA":
        if image is None:
            return None
        raise RuntimeError("Apply a camera before assigning a background image")

    camera_data = camera.data
    if not hasattr(camera_data, "background_images"):
        raise RuntimeError("This Blender camera does not support background reference images")

    _remove_legacy_camera_background_plane()
    backgrounds = camera_data.background_images

    if image is None:
        remove_camera_background(context)
        return None

    image_width = int(image.size[0])
    image_height = int(image.size[1])
    if image_width <= 0 or image_height <= 0:
        raise RuntimeError("Background image has invalid dimensions")

    managed = next(
        (item for item in backgrounds if _camera_background_is_managed(item, camera_data)),
        None,
    )
    if managed is None:
        try:
            camera_data["locoland_previous_show_background_images"] = bool(camera_data.show_background_images)
        except Exception:
            pass
        managed = backgrounds.new()
        try:
            managed["locoland_exporter_reference"] = True
        except Exception:
            # Keep the object recognizable for this session even if a future
            # Blender build removes ID-property support from this RNA wrapper.
            pass

    managed.image = image
    managed.alpha = 1.0
    managed.display_depth = "BACK"
    managed.show_background_image = True
    managed.show_on_foreground = False
    try:
        managed.frame_method = "CROP"
    except Exception:
        pass
    managed.show_expanded = False
    camera_data.show_background_images = True

    # Retain the source dimensions as camera custom data for inspection and
    # update the scale driver against the source Image datablock directly.
    camera_data["locoland_background_image_y"] = float(image_height)
    camera_data["locoland_background_image_name"] = str(image.name)
    index = next(i for i, item in enumerate(backgrounds) if item == managed)
    _background_scale_driver(camera_data, scene, image, index)
    try:
        context.view_layer.update()
    except Exception:
        pass
    return managed


def _remove_legacy_lighting_objects() -> None:
    """Remove only the add-on's old multi-light helper objects.

    User-created lights with unrelated names are left untouched. The camera
    pivot and camera objects are not included in this cleanup list.
    """
    import bpy

    for name in LEGACY_LIGHT_OBJECT_NAMES:
        obj = bpy.data.objects.get(name)
        if obj is None:
            continue
        data = getattr(obj, "data", None)
        try:
            bpy.data.objects.remove(obj, do_unlink=True)
        except Exception:
            continue
        if data is not None and getattr(data, "users", 1) == 0:
            try:
                bpy.data.lights.remove(data)
            except Exception:
                pass


def _ensure_sun_object(context, collection):
    """Create or repair the single Locoland Sun object in the export rig."""
    import bpy

    sun = _find_scene_object(context.scene, SUN_LIGHT_NAME)
    if sun is not None and (
        getattr(sun, "type", None) != "LIGHT"
        or getattr(getattr(sun, "data", None), "type", None) != "SUN"
    ):
        old_data = getattr(sun, "data", None)
        bpy.data.objects.remove(sun, do_unlink=True)
        if old_data is not None and getattr(old_data, "users", 1) == 0:
            try:
                bpy.data.lights.remove(old_data)
            except Exception:
                pass
        sun = None

    if sun is None:
        light_data = bpy.data.lights.new(SUN_LIGHT_NAME, "SUN")
        sun = bpy.data.objects.new(SUN_LIGHT_NAME, light_data)
        collection.objects.link(sun)
    else:
        _link_to_collection(sun, collection)
    return sun


def _migrate_legacy_sun_angle(settings) -> None:
    """Move untouched v1.1.3's 0.018-radian default to the new 2.5-degree default."""
    if settings is None:
        return
    try:
        if bool(settings.get("_locoland_sun_angle_v114_migrated", False)):
            return
        old_default = 0.018
        current = float(getattr(settings, "lighting_direct_angle", math.radians(2.5)))
        if abs(current - old_default) <= 1.0e-6:
            settings.lighting_direct_angle = math.radians(2.5)
        settings["_locoland_sun_angle_v114_migrated"] = True
    except Exception:
        # Non-Blender test doubles and read-only settings may not support ID properties.
        pass


def apply_locoland_lighting(context):
    """Apply the one configurable Sun light used by all Locoland render modes.

    Position and aim are local to the camera pivot. No fill lights, world
    overrides, lighting profiles, AO presets, or secondary shadow controls are
    created or changed. The single Shadows property maps directly to
    ``Sun.data.use_shadow``.
    """
    import bpy

    scene = context.scene
    settings = getattr(scene, "locoland_vid_export", None)
    _migrate_legacy_sun_angle(settings)
    collection = _ensure_collection(context, RIG_COLLECTION_NAME)
    pivot = get_camera_pivot(create_missing=True, collection=collection, scene=scene)
    if pivot is None:
        raise RuntimeError("Locoland camera pivot could not be created")

    # Remove legacy lights produced by earlier multi-light versions. Existing
    # user lights with other names are preserved.
    _remove_legacy_lighting_objects()

    sun = _ensure_sun_object(context, collection)
    # The Sun is a child of the same pivot as the camera. Direction exports
    # rotate this pivot, so the light's position and aiming direction remain
    # camera-relative and always illuminate the sprite from the same side.
    sun.parent = pivot
    try:
        from mathutils import Matrix
        sun.matrix_parent_inverse = Matrix.Identity(4)
    except Exception:
        pass
    try:
        sun.parent_type = "OBJECT"
        sun.rotation_mode = "XYZ"
    except Exception:
        pass
    sun.location = tuple(float(v) for v in getattr(
        settings, "lighting_direct_location", (-0.49, -0.35, 0.80)
    ))
    _look_at_local_point(sun, tuple(float(v) for v in getattr(
        settings, "lighting_direct_target", (0.0, 0.0, 0.0)
    )))
    sun.scale = (1.0, 1.0, 1.0)
    sun.hide_render = False
    try:
        sun.hide_set(False)
    except Exception:
        pass

    light_data = sun.data
    light_data.energy = max(0.0, float(getattr(settings, "lighting_direct_energy", 5.0)))
    light_data.angle = max(0.0, min(math.pi, float(getattr(
        settings, "lighting_direct_angle", math.radians(2.5)
    ))))
    light_data.color = (1.0, 1.0, 1.0)
    light_data.use_shadow = bool(getattr(settings, "lighting_direct_shadow", True))

    context.view_layer.update()
    remember_locoland_rig_sync_snapshot(scene)
    return {SUN_LIGHT_NAME: sun}


def _scene_sync_key(scene) -> int:
    try:
        return int(scene.as_pointer())
    except Exception:
        return id(scene)


def set_locoland_rig_sync_active(scene, active: bool) -> None:
    """Set a transient, non-persistent synchronization guard for one scene."""
    if scene is None:
        return
    key = _scene_sync_key(scene)
    if active:
        _RIG_SYNC_ACTIVE_SCENES.add(key)
    else:
        _RIG_SYNC_ACTIVE_SCENES.discard(key)


def is_locoland_rig_sync_active(scene) -> bool:
    """Return whether the add-on is currently mirroring settings and rig state."""
    return scene is not None and _scene_sync_key(scene) in _RIG_SYNC_ACTIVE_SCENES


def _locoland_rig_sync_signature(scene):
    """Return the exposed camera/Sun rig values used to detect manual edits."""
    import bpy
    pivot = _find_scene_object(scene, CAMERA_PIVOT_NAME)
    camera = _find_scene_object(scene, "Camera (Game) render")
    target = _find_scene_object(scene, "Camera (Game) render.Target")
    sun = _find_scene_object(scene, SUN_LIGHT_NAME)

    def vector(value):
        try:
            return tuple(round(float(component), 6) for component in value)
        except Exception:
            return ()

    camera_data = getattr(camera, "data", None) if camera else None
    sun_data = getattr(sun, "data", None) if sun else None
    return (
        vector(getattr(pivot, "location", ())),
        vector(getattr(pivot, "rotation_euler", ())),
        vector(getattr(pivot, "scale", ())),
        vector(getattr(camera, "location", ())),
        vector(getattr(camera, "rotation_euler", ())),
        round(float(getattr(camera_data, "ortho_scale", 0.0)), 6) if camera_data else None,
        round(float(getattr(camera_data, "shift_x", 0.0)), 6) if camera_data else None,
        round(float(getattr(camera_data, "shift_y", 0.0)), 6) if camera_data else None,
        vector(getattr(target, "location", ())),
        vector(getattr(sun, "location", ())),
        vector(getattr(sun, "rotation_euler", ())),
        round(float(getattr(sun_data, "energy", 0.0)), 6) if sun_data else None,
        round(float(getattr(sun_data, "angle", 0.0)), 6) if sun_data else None,
        bool(getattr(sun_data, "use_shadow", False)) if sun_data else None,
    )


def _camera_settings_sync_signature(scene):
    settings = getattr(scene, "locoland_vid_export", None)
    if settings is None:
        return None
    names = (
        "camera_ortho_scale", "camera_distance", "camera_height", "camera_target_z",
        "camera_shift_x", "camera_shift_y", "camera_yaw_offset_deg",
    )
    return tuple(round(float(getattr(settings, name)), 6) for name in names)


def _lighting_settings_sync_signature(scene):
    settings = getattr(scene, "locoland_vid_export", None)
    if settings is None:
        return None
    location = tuple(round(float(value), 6) for value in settings.lighting_direct_location)
    target = tuple(round(float(value), 6) for value in settings.lighting_direct_target)
    return (
        location, target,
        round(float(settings.lighting_direct_energy), 6),
        round(float(settings.lighting_direct_angle), 6),
        bool(settings.lighting_direct_shadow),
    )


def _make_scene_sync_context(scene):
    """Build the minimal context required by rig appliers for a known scene."""
    from types import SimpleNamespace
    view_layer = None
    try:
        view_layer = getattr(scene.view_layers, "active", None)
        if view_layer is None and len(scene.view_layers):
            view_layer = scene.view_layers[0]
    except Exception:
        pass
    if view_layer is None:
        try:
            import bpy
            if bpy.context.scene == scene:
                view_layer = bpy.context.view_layer
        except Exception:
            pass
    if view_layer is None:
        raise RuntimeError(f"No active view layer is available for scene '{getattr(scene, 'name', '<unnamed>')}'")
    return SimpleNamespace(scene=scene, view_layer=view_layer)


def remember_locoland_rig_sync_snapshot(scene) -> None:
    """Record both sides of the bidirectional camera/Sun synchronization."""
    try:
        _RIG_SYNC_SIGNATURES[_scene_sync_key(scene)] = {
            "rig": _locoland_rig_sync_signature(scene),
            "camera_settings": _camera_settings_sync_signature(scene),
            "lighting_settings": _lighting_settings_sync_signature(scene),
        }
    except Exception:
        pass


def forget_locoland_rig_sync_snapshot(scene=None) -> None:
    """Clear one or all snapshots when the add-on is unregistered."""
    if scene is None:
        _RIG_SYNC_SIGNATURES.clear()
        _RIG_SYNC_ACTIVE_SCENES.clear()
    else:
        key = _scene_sync_key(scene)
        _RIG_SYNC_SIGNATURES.pop(key, None)
        _RIG_SYNC_ACTIVE_SCENES.discard(key)


def sync_locoland_settings_from_rig(scene) -> bool:
    """Synchronize UI settings and scene rig in both directions.

    Property update callbacks provide immediate feedback. This depsgraph fallback
    also detects settings edits by signature, so synchronization remains reliable
    when Blender invokes an update callback with a missing/stale context. Manual
    object edits are mirrored back into the PropertyGroup when only the rig side
    changed since the previous snapshot.
    """
    import bpy
    settings = getattr(scene, "locoland_vid_export", None)
    if settings is None or not scene_has_locoland_rig(scene):
        return False
    try:
        if bool(settings.export_busy) or is_locoland_rig_sync_active(scene):
            return False
    except Exception:
        if bool(getattr(settings, "export_busy", False)):
            return False

    key = _scene_sync_key(scene)
    rig_signature = _locoland_rig_sync_signature(scene)
    camera_settings_signature = _camera_settings_sync_signature(scene)
    lighting_settings_signature = _lighting_settings_sync_signature(scene)
    previous = _RIG_SYNC_SIGNATURES.get(key)
    if previous is None:
        remember_locoland_rig_sync_snapshot(scene)
        return False

    # Migrate the tuple format used by the earlier v1.2.0 synchronization.
    if not isinstance(previous, dict):
        previous = {
            "rig": previous,
            "camera_settings": camera_settings_signature,
            "lighting_settings": lighting_settings_signature,
        }
        _RIG_SYNC_SIGNATURES[key] = previous

    camera_settings_changed = camera_settings_signature != previous.get("camera_settings")
    lighting_settings_changed = lighting_settings_signature != previous.get("lighting_settings")
    rig_changed = rig_signature != previous.get("rig")

    # Settings changes have priority when both sides changed during the same
    # Blender update cycle; this is the expected path for panel interaction.
    if camera_settings_changed or lighting_settings_changed:
        try:
            set_locoland_rig_sync_active(scene, True)
            sync_context = _make_scene_sync_context(scene)
            if camera_settings_changed:
                apply_locoland_camera_rig(sync_context)
            if lighting_settings_changed:
                apply_locoland_lighting(sync_context)
        except Exception as exc:
            from .diagnostics import log_script_exception
            log_script_exception("Exporter settings to camera/light rig synchronization", exc, settings)
        finally:
            set_locoland_rig_sync_active(scene, False)
        remember_locoland_rig_sync_snapshot(scene)
        return True

    if not rig_changed:
        return False

    pivot = _find_scene_object(scene, CAMERA_PIVOT_NAME)
    camera = _find_scene_object(scene, "Camera (Game) render")
    target = _find_scene_object(scene, "Camera (Game) render.Target")
    sun = _find_scene_object(scene, SUN_LIGHT_NAME)
    if camera is None or pivot is None or target is None or sun is None:
        remember_locoland_rig_sync_snapshot(scene)
        return False

    try:
        set_locoland_rig_sync_active(scene, True)
        # Camera object transforms are local to LocolandCameraPivot.
        settings.camera_height = float(camera.location.z)
        settings.camera_distance = max(0.01, -float(camera.location.y))
        settings.camera_target_z = float(target.location.z)
        settings.camera_ortho_scale = max(0.01, float(camera.data.ortho_scale))
        settings.camera_shift_x = float(camera.data.shift_x)
        settings.camera_shift_y = float(camera.data.shift_y)
        settings.camera_yaw_offset_deg = math.degrees(float(pivot.rotation_euler.z))

        # Preserve the configured aim distance; a Sun stores a direction only.
        old_location = tuple(float(v) for v in settings.lighting_direct_location)
        old_target = tuple(float(v) for v in settings.lighting_direct_target)
        old_distance = math.sqrt(sum((a - b) ** 2 for a, b in zip(old_location, old_target)))
        if old_distance < 1.0e-5:
            old_distance = 1.0
        from mathutils import Vector
        direction = sun.rotation_euler.to_matrix() @ Vector((0.0, 0.0, -1.0))
        if direction.length > 1.0e-8:
            direction.normalize()
        sun_location = Vector(tuple(float(v) for v in sun.location))
        sun_target = sun_location + direction * old_distance
        settings.lighting_direct_location = tuple(sun_location)
        settings.lighting_direct_target = tuple(sun_target)
        settings.lighting_direct_energy = float(sun.data.energy)
        settings.lighting_direct_angle = float(sun.data.angle)
        settings.lighting_direct_shadow = bool(sun.data.use_shadow)
    except Exception as exc:
        from .diagnostics import log_script_exception
        log_script_exception("Camera/light rig to exporter settings synchronization", exc, settings)
    finally:
        set_locoland_rig_sync_active(scene, False)

    remember_locoland_rig_sync_snapshot(scene)
    return True


def _object_and_descendants(obj):
    out = [obj]
    try:
        out.extend(list(obj.children_recursive))
    except Exception:
        pass
    return out

def exportable_objects(context, selected_only: bool = True):
    allowed = {"MESH", "CURVE", "SURFACE", "META", "FONT"}
    source = []
    if selected_only and context.selected_objects:
        seen = set()
        for obj in context.selected_objects:
            for item in _object_and_descendants(obj):
                if item.name not in seen:
                    seen.add(item.name)
                    source.append(item)
    else:
        root = None
        try:
            import bpy
            root = bpy.data.objects.get(OBJECT_ROOT_NAME)
            if root is None:
                root = next((bpy.data.objects.get(name) for name in LEGACY_OBJECT_ROOT_NAMES if bpy.data.objects.get(name) is not None), None)
        except Exception:
            root = None
        if root is not None:
            source = _object_and_descendants(root)
        else:
            source = list(context.scene.objects)
    out = []
    for obj in source:
        try:
            if bool(obj.get("locoland_vid_shadow_preview", False)):
                continue
        except Exception:
            pass
        if obj.name in HELPER_OBJECT_NAMES or obj.name == OBJECT_ROOT_NAME:
            continue
        if obj.type in {"CAMERA", "LIGHT", "EMPTY"}:
            continue
        if obj.type not in allowed:
            continue
        if getattr(obj, "hide_render", False) or obj.hide_get():
            continue
        out.append(obj)
    # Prefer the import collection when selection did not provide objects.
    if not out and not selected_only:
        try:
            import bpy
            col = bpy.data.collections.get(MODEL_COLLECTION_NAME)
            if col is None:
                col = next((bpy.data.collections.get(name) for name in LEGACY_MODEL_COLLECTION_NAMES if bpy.data.collections.get(name) is not None), None)
            if col:
                for obj in col.all_objects:
                    if obj.type in allowed and obj.name not in HELPER_OBJECT_NAMES and not obj.hide_render and not obj.hide_get():
                        out.append(obj)
        except Exception:
            pass
    return out

def _is_export_model_object(obj) -> bool:
    if obj is None:
        return False
    try:
        if bool(obj.get("locoland_vid_shadow_preview", False)):
            return False
    except Exception:
        pass
    if obj.name in HELPER_OBJECT_NAMES or obj.name == OBJECT_ROOT_NAME:
        return False
    if getattr(obj, "type", None) in {"CAMERA", "LIGHT", "EMPTY"}:
        return False
    if getattr(obj, "type", None) not in RENDERABLE_MODEL_TYPES:
        return False
    try:
        if getattr(obj, "hide_render", False) or obj.hide_get():
            return False
    except Exception:
        if getattr(obj, "hide_render", False):
            return False
    return True

def object_core_objects(context) -> list:
    """Return the locked object list for Object Core / ZBuffer work.

    Object Core must not depend on the current Blender selection; a selected
    helper/proxy plane can otherwise become the exported object.  Preference:
      1) objects inside Locoland VID Export Model collection;
      2) descendants of LocolandVID_ObjectRoot;
      3) all non-helper renderable scene objects as a last-resort fallback.
    """
    import bpy
    seen = set()
    out = []

    def add(obj):
        if obj and obj.name not in seen and _is_export_model_object(obj):
            seen.add(obj.name)
            out.append(obj)

    col = bpy.data.collections.get(MODEL_COLLECTION_NAME)
    if col is None:
        col = next((bpy.data.collections.get(name) for name in LEGACY_MODEL_COLLECTION_NAMES if bpy.data.collections.get(name) is not None), None)
    if col is not None:
        try:
            for obj in col.all_objects:
                add(obj)
        except Exception:
            for obj in col.objects:
                add(obj)
    if out:
        return out

    root = bpy.data.objects.get(OBJECT_ROOT_NAME)
    if root is None:
        root = next((bpy.data.objects.get(name) for name in LEGACY_OBJECT_ROOT_NAMES if bpy.data.objects.get(name) is not None), None)
    if root is not None:
        for obj in _object_and_descendants(root):
            add(obj)
    if out:
        return out

    for obj in context.scene.objects:
        add(obj)
    return out

def begin_object_render_isolation(context, objects):
    """Hide non-target renderable geometry while Object Core renders.

    The scene may contain old test planes/proxies.  This isolation keeps cameras,
    lights and helpers active, but ensures only the locked object list contributes
    pixels/depth to source/Z renders.  Returns state for restore.
    """
    target_names = {obj.name for obj in objects}
    states = []
    for obj in context.scene.objects:
        if getattr(obj, "type", None) not in RENDERABLE_MODEL_TYPES:
            continue
        old = bool(getattr(obj, "hide_render", False))
        should_hide = obj.name not in target_names
        if old != should_hide:
            states.append((obj, old))
            obj.hide_render = should_hide
    context.view_layer.update()
    return states

def restore_object_render_isolation(context, states) -> None:
    for obj, old_hide_render in states:
        try:
            obj.hide_render = old_hide_render
        except ReferenceError:
            pass
    context.view_layer.update()

def world_bbox_points(objects, context=None, evaluated: bool = True):
    """Return world-space bbox corners for render fitting.

    use evaluated depsgraph bounds when available.  Large imported
    objects with modifiers/armatures can render outside the stale object
    bound_box, which caused the color/alpha capture to clip while the projected
    REAL mesh still covered the full evaluated geometry.
    """
    from mathutils import Vector
    pts = []
    depsgraph = None
    if evaluated and context is not None:
        try:
            depsgraph = context.evaluated_depsgraph_get()
        except Exception:
            depsgraph = None
    for obj in objects:
        if not hasattr(obj, "bound_box"):
            continue
        src = obj
        mw = getattr(obj, "matrix_world", None)
        if depsgraph is not None:
            try:
                src = obj.evaluated_get(depsgraph)
                mw = src.matrix_world
            except Exception:
                src = obj
                mw = getattr(obj, "matrix_world", None)
        if mw is None:
            continue
        try:
            corners = list(src.bound_box)
        except Exception:
            corners = list(getattr(obj, "bound_box", []))
            mw = getattr(obj, "matrix_world", mw)
        for corner in corners:
            pts.append(mw @ Vector(corner))
    return pts

def bbox_from_points(pts):
    from mathutils import Vector
    if not pts:
        raise RuntimeError("No bounding box points available for camera fitting")
    mn = Vector((min(p.x for p in pts), min(p.y for p in pts), min(p.z for p in pts)))
    mx = Vector((max(p.x for p in pts), max(p.y for p in pts), max(p.z for p in pts)))
    return mn, mx, (mn + mx) * 0.5, (mx - mn)

def center_objects_to_origin(objects):
    """Center the single-scene model on the original exporter scene origin.

    this is the only automatic placement action used by the
    strict-original workflow, and it is invoked only by the explicit
    Center Object To Scene button.  It does not touch the camera.

    If imported parts are parented under LocolandVID_ObjectRoot, move the root once.
    Otherwise move top-level transform roots once, so multi-part objects keep
    their relative offsets.
    """
    from mathutils import Vector
    pts = world_bbox_points(objects, context=None, evaluated=False)
    mn, mx, center, size = bbox_from_points(pts)
    delta = Vector((-center.x, -center.y, -mn.z))

    object_set = {obj.name for obj in objects}
    move_targets = []
    seen = set()

    try:
        import bpy
        root = bpy.data.objects.get(OBJECT_ROOT_NAME)
    except Exception:
        root = None

    def is_descendant_of(obj, parent):
        cur = getattr(obj, "parent", None)
        while cur is not None:
            if cur == parent:
                return True
            cur = getattr(cur, "parent", None)
        return False

    if root is not None and any(is_descendant_of(obj, root) for obj in objects):
        move_targets.append(root)
        seen.add(root.name)

    for obj in objects:
        if root is not None and is_descendant_of(obj, root):
            continue
        cur = obj
        while getattr(cur, "parent", None) is not None and getattr(cur.parent, "name", "") in object_set:
            cur = cur.parent
        if cur.name not in seen:
            move_targets.append(cur)
            seen.add(cur.name)

    for obj in move_targets:
        # Apply the same world-space translation to every transform root.
        # Updating local ``location`` directly is incorrect under rotated or
        # scaled parents: the same local delta becomes a different world-space
        # vector for each hierarchy, which can pull assembled parts apart.
        world_matrix = obj.matrix_world.copy()
        world_matrix.translation = world_matrix.translation + delta
        obj.matrix_world = world_matrix
    return center, size

def rotate_camera_pivot_for_direction(context, direction_index: int, direction_count: int, base_rotation=None) -> None:
    """Set the camera pivot direction using the original Max macro order.

    The 3ds Max macros render the first frame at the current pivot rotation,
    then apply incremental Z rotations of 360/NoDir. Blender must
    therefore preserve the user/template base rotation and add the direction
    step on top instead of resetting Z to an absolute angle.
    """
    pivot = get_camera_pivot()
    if pivot is None:
        raise RuntimeError("Locoland camera pivot not found. Apply the camera rig before rendering directions.")
    try:
        pivot.rotation_mode = "XYZ"
    except Exception:
        pass
    if base_rotation is None:
        base = pivot.rotation_euler.copy()
    else:
        base = base_rotation.copy()
    angle = (2.0 * math.pi * float(direction_index)) / max(1, int(direction_count))
    pivot.rotation_euler = base
    pivot.rotation_euler[2] = float(base.z) + angle
    context.view_layer.update()

