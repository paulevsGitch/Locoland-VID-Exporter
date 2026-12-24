# SPDX-License-Identifier: MIT



_FPS_SYNC_HANDLER = None


def register_fps_sync():
    """Watch scene FPS changes and mirror them to VID frame duration fields."""
    global _FPS_SYNC_HANDLER
    import bpy
    from bpy.app.handlers import persistent

    if _FPS_SYNC_HANDLER is None:
        @persistent
        def _handler(scene, _depsgraph):
            settings = getattr(scene, "locoland_vid_export", None)
            if settings is None:
                return
            try:
                if bool(settings.get("_fps_syncing", False)):
                    return
            except Exception:
                pass
            try:
                fps = max(0.001, float(scene.render.fps))
                fps_base = max(0.001, float(scene.render.fps_base))
                signature = f"{fps:.6f}|{fps_base:.6f}"
                previous = settings.get("_fps_last_signature")
                if previous == signature:
                    return
                frame_ms = max(1, min(10000, int(round(1000.0 * fps_base / fps))))
                settings["_fps_syncing"] = True
                settings.frame_speed = frame_ms
                settings["_fps_last_signature"] = signature
            except Exception:
                pass
            finally:
                try:
                    settings["_fps_syncing"] = False
                except Exception:
                    pass

        _FPS_SYNC_HANDLER = _handler

    handlers = bpy.app.handlers.depsgraph_update_post
    if _FPS_SYNC_HANDLER not in handlers:
        handlers.append(_FPS_SYNC_HANDLER)


def unregister_fps_sync():
    """Unregister the Blender FPS watcher."""
    global _FPS_SYNC_HANDLER
    try:
        import bpy
        if _FPS_SYNC_HANDLER in bpy.app.handlers.depsgraph_update_post:
            bpy.app.handlers.depsgraph_update_post.remove(_FPS_SYNC_HANDLER)
    except Exception:
        pass


def register_props():
    import bpy
    import math
    from bpy.props import BoolProperty, EnumProperty, FloatProperty, FloatVectorProperty, IntProperty, PointerProperty, StringProperty
    from .export_modes import enum_items_export_modes

    def _apply_render_size(self, context):
        if context is None or not hasattr(context, "scene"):
            return
        context.scene.render.resolution_x = int(max(1, self.render_width))
        context.scene.render.resolution_y = int(max(1, self.render_height))
        context.scene.render.resolution_percentage = 100

    def _on_size_preset_changed(self, context):
        if self.render_size_preset != "CUSTOM":
            w, h = self.render_size_preset.split("x", 1)
            self.render_width = int(w)
            self.render_height = int(h)
        _apply_render_size(self, context)

    def _on_render_size_changed(self, context):
        if self.render_size_preset != "CUSTOM":
            expected = self.render_size_preset.split("x", 1)
            if int(expected[0]) != int(self.render_width) or int(expected[1]) != int(self.render_height):
                self.render_size_preset = "CUSTOM"
        _apply_render_size(self, context)

    def _on_mesh_changed(self, context):
        """Keep output resolution aligned with the selected Locoland shape hint."""
        _apply_render_size(self, context)

    def _on_pf_changed(self, context):
        """Apply the render size when a fixed palette profile is selected."""
        _apply_render_size(self, context)

    def _on_framespeed_changed(self, context):
        """Keep Blender FPS and the VID millisecond frame duration in sync."""
        if context is None or not getattr(context, "scene", None):
            return
        try:
            if bool(self.get("_fps_syncing", False)):
                return
        except Exception:
            pass
        try:
            ms = max(1, int(self.frame_speed))
            fps = max(1, min(1000, int(round(1000.0 / ms))))
            self["_fps_syncing"] = True
            context.scene.render.fps = fps
            # Preserve the exact integer-millisecond duration while keeping a
            # conventional integer FPS value in Blender's render settings.
            context.scene.render.fps_base = (fps * ms) / 1000.0
            self["_fps_last_signature"] = f"{float(context.scene.render.fps):.6f}|{float(context.scene.render.fps_base):.6f}"
        except Exception:
            pass
        finally:
            try:
                self["_fps_syncing"] = False
            except Exception:
                pass

    def _on_lighting_shadow_changed(self, context):
        """Keep the checkbox synchronized with the existing Sun light."""
        if context is None:
            return
        try:
            from .scene_setup import sync_locoland_sun_shadows
            sync_locoland_sun_shadows(self, context)
        except Exception:
            pass

    def _on_camera_background_image_changed(self, context):
        """Update the viewport-only native camera reference image when its image is changed."""
        if context is None or not getattr(context, "scene", None):
            return
        try:
            from .scene_setup import apply_camera_background
            apply_camera_background(context, self.camera_background_image)
        except Exception as exc:
            try:
                self.last_status = f"Background image: {exc}"[:512]
            except Exception:
                pass

    size_items = (
        ("64x64", "64 x 64", "Small sprite test", 0),
        ("96x96", "96 x 96", "Medium sprite", 1),
        ("120x120", "120 x 120", "Original template default", 2),
        ("128x128", "128 x 128", "Power-of-two compatible test", 3),
        ("160x160", "160 x 160", "Large sprite", 4),
        ("256x256", "256 x 256", "Large power-of-two sprite", 5),
        ("512x512", "512 x 512", "High detail sprite/object", 6),
        ("1024x1024", "1024 x 1024", "Maximum test size", 7),
        ("CUSTOM", "Custom", "Use Width/Height fields", 8),
    )

    class LocolandVIDExportSettings(bpy.types.PropertyGroup):
        export_mode: EnumProperty(name="Export Preset", items=enum_items_export_modes(), default="UNIT_MONSTER_VIDZ", description="Choose one of the two supported Locoland VID sprite formats.")
        pixel_format: EnumProperty(
            name="Pixel Format",
            items=(
                ("P8", "P8 Palette", "Locoland RGB palette with inline depth for Object with Z", 0),
                ("A8P8", "A8P8 Alpha Palette", "Locoland BGRA palette for Transparent Object", 1),
            ),
            default="P8",
            update=_on_pf_changed,
        )
        mesh: EnumProperty(
            name="Shape Hint",
            items=(
                ("REAL", "Object", "Locoland object sprite", 0),
                ("VERT_PLANE", "Transparent Sprite", "Locoland transparent sprite", 1),
            ),
            default="REAL",
            update=_on_mesh_changed,
        )
        frame_speed: IntProperty(name="Frame Speed (ms)", default=42, min=1, max=10000, update=_on_framespeed_changed)
        direction: IntProperty(name="Direction", default=1, min=1, max=32)
        zbuffer: BoolProperty(name="Inline VID-Z / 0x001D", default=False, description="Locoland inline per-pixel depth words inside DATA. Gameplay volume still comes from OBJECTS.INI SizeXYZ/MoveMask/Property.")
        render_size_preset: EnumProperty(name="VID Size", items=size_items, default="120x120", update=_on_size_preset_changed)
        render_width: IntProperty(name="Width", default=120, min=1, max=4096, update=_on_render_size_changed)
        render_height: IntProperty(name="Height", default=120, min=1, max=4096, update=_on_render_size_changed)
        output_path: StringProperty(name="Output VID", default="", subtype="FILE_PATH", description="Required. Choose the target .vid file before export; no implicit render_temp.vid fallback is used.")
        render_before_export: BoolProperty(name="Render before export", default=True)
        visual_render_window: BoolProperty(name="Blender Render Window", default=False, description="Optional Blender render window. Disabled by default because Blender can still look unresponsive during heavy frames.")
        animation_overwrite_output: BoolProperty(name="Overwrite Output VID", default=True, description="Replace the selected output VID after the complete animation has rendered")
        camera_ortho_scale: FloatProperty(name="Zoom", default=5.0, min=0.01, max=1000.0, soft_min=1.0, soft_max=10.0, description="Orthographic scale. Smaller value zooms in and increases projected sprite size")
        camera_distance: FloatProperty(name="Distance", default=64.9448, min=0.01, max=1000.0, soft_min=1.0, soft_max=20.0, description="Camera local distance from target along -Y")
        camera_height: FloatProperty(name="Height", default=76.0406, min=-1000.0, max=1000.0, soft_min=0.0, soft_max=20.0, description="Camera local height. Higher values show more top/isometric view")
        camera_target_z: FloatProperty(name="Target Z", default=0.0, min=-1000.0, max=1000.0, soft_min=-2.0, soft_max=5.0, description="Camera target height inside the Locoland camera pivot")
        camera_shift_x: FloatProperty(name="Frame X", default=0.0, min=-2.0, max=2.0, soft_min=-0.25, soft_max=0.25, description="Camera frame horizontal anchor. Use only for matching original Max/VidViewer sprite placement without moving the model")
        camera_shift_y: FloatProperty(name="Frame Y", default=0.0, min=-2.0, max=2.0, soft_min=-0.25, soft_max=0.25, description="Camera frame vertical anchor. Use only for matching original Max/VidViewer sprite placement without moving the model")
        camera_yaw_offset_deg: FloatProperty(name="Yaw Offset", default=0.0, min=-360.0, max=360.0, soft_min=-45.0, soft_max=45.0, description="Base camera-pivot Z rotation in degrees before direction macros rotate it")
        camera_background_image: PointerProperty(
            name="Background Image", type=bpy.types.Image,
            description="Viewport-only camera reference image (not rendered); opaque and scaled by image height / render height",
            update=_on_camera_background_image_changed,
        )
        writer_mode: EnumProperty(
            name="VID Writer Profile",
            items=(
                ("OBJECT_PSEUDO3D", "Object with Z", "Indexed sprite DATA with inline depth words", 0),
                ("SAFE_SPRITE_BASELINE", "Transparent Object", "Indexed sprite DATA with BGRA palette alpha", 1),
            ),
            default="OBJECT_PSEUDO3D",
        )


        # One Sun light. Position and aim are local to LocolandCameraPivot.
        # The Shadows checkbox maps directly to the Sun datablock's use_shadow.
        lighting_direct_location: FloatVectorProperty(
            name="Position", size=3, default=(-0.49, -0.35, 0.80), subtype="XYZ",
            description="Sun position in camera-pivot local coordinates",
        )
        lighting_direct_target: FloatVectorProperty(
            name="Aim At", size=3, default=(0.0, 0.0, 0.0), subtype="XYZ",
            description="Point the Sun aims at in camera-pivot local coordinates",
        )
        lighting_direct_energy: FloatProperty(
            name="Strength", default=5.0, min=0.0, max=20.0,
            soft_min=0.0, soft_max=8.0,
            description="Energy of the single Locoland Sun light",
        )
        lighting_direct_angle: FloatProperty(
            name="Angle", default=math.radians(2.5), min=0.0, max=math.pi,
            soft_min=0.0, soft_max=math.radians(20.0), subtype="ANGLE",
            unit="ROTATION", precision=1,
            description="Sun angular size in degrees; larger values produce softer shadows",
        )
        lighting_direct_shadow: BoolProperty(
            name="Shadows", default=True,
            description="Enable or disable shadows on the Locoland Sun light",
            update=_on_lighting_shadow_changed,
        )


        last_status: StringProperty(name="Last Status", default="", maxlen=512)

        # Animation slots correspond to OBJECTS.INI animation indices.
        render_log: StringProperty(name="Render Log", default="", maxlen=8192)

        # Export progress state. Visual/UI only: does not change writer, render
        # render engine, camera, palette, or inline VID-Z behavior.
        export_busy: BoolProperty(name="Export In Progress", default=False)
        export_progress_label: StringProperty(name="Current Task", default="", maxlen=128)
        export_progress_note: StringProperty(name="Progress Note", default="", maxlen=256)
        export_progress_started_at: StringProperty(name="Started", default="", maxlen=32)
        export_progress_started_ts: FloatProperty(name="Started Time", default=0.0)
        export_progress_elapsed: FloatProperty(name="Elapsed Seconds", default=0.0)
        export_progress_current: IntProperty(name="Progress Current", default=0, min=0)
        export_progress_total: IntProperty(name="Progress Total", default=0, min=0)
        export_progress_percent: IntProperty(name="Progress", default=0, min=0, max=100)

    bpy.utils.register_class(LocolandVIDExportSettings)
    bpy.types.Scene.locoland_vid_export = PointerProperty(type=LocolandVIDExportSettings)

    # Migrate the former Scene pointer-property key once. This keeps scene files
    # created by older AS1-named builds usable without retaining the old API.
    legacy_pointer_key = "as1_vid_export"
    for scene in getattr(bpy.data, "scenes", []):
        try:
            legacy = scene.get(legacy_pointer_key)
            if not legacy:
                continue
            current = scene.locoland_vid_export
            for key in legacy.keys():
                if hasattr(current, key):
                    value = legacy[key]
                    try:
                        setattr(current, key, tuple(value) if hasattr(value, "to_list") else value)
                    except Exception:
                        try:
                            setattr(current, key, value[:])
                        except Exception:
                            pass
            # Promote untouched pre-Locoland defaults to the current developer
            # defaults, while preserving any user-customized values.
            old_location = tuple(float(v) for v in getattr(current, "lighting_direct_location", ()))
            old_target = tuple(float(v) for v in getattr(current, "lighting_direct_target", ()))
            if len(old_location) == 3 and all(abs(a - b) < 1.0e-5 for a, b in zip(old_location, (-1.35, -4.95, 8.10))):
                current.lighting_direct_location = (-0.49, -0.35, 0.80)
            if len(old_target) == 3 and all(abs(a - b) < 1.0e-5 for a, b in zip(old_target, (0.0, -0.18, 0.66))):
                current.lighting_direct_target = (0.0, 0.0, 0.0)
            if abs(float(getattr(current, "lighting_direct_energy", 5.0)) - 3.10) < 1.0e-5:
                current.lighting_direct_energy = 5.0
            try:
                del scene[legacy_pointer_key]
            except Exception:
                pass
        except Exception:
            pass
    return LocolandVIDExportSettings


def unregister_props(cls):
    import bpy
    if hasattr(bpy.types.Scene, "locoland_vid_export"):
        del bpy.types.Scene.locoland_vid_export
    bpy.utils.unregister_class(cls)
