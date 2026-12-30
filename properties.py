# SPDX-License-Identifier: MIT



_FPS_SYNC_HANDLER = None
_RIG_SYNC_HANDLER = None
_SHADOW_PREVIEW_FRAME_HANDLER = None


def _log_property_exception(operation, exception, settings=None):
    """Print property-update failures with the full Blender/Python traceback."""
    try:
        from .diagnostics import log_script_exception
        log_script_exception(operation, exception, settings)
    except Exception:
        # Diagnostics must never replace the original property-update exception.
        pass

def _remove_shadow_preview_for_settings(settings, context=None):
    """Remove a stale viewport-only preview after a preset/mode change."""
    scene = getattr(context, "scene", None) if context is not None else None
    if scene is None:
        scene = getattr(settings, "id_data", None)
    if scene is None or not hasattr(scene, "objects"):
        return
    try:
        from .render.silhouette_preview import remove_shadow_preview
        remove_shadow_preview(scene)
    except Exception as exc:
        _log_property_exception("Hide Silhouette shadow preview", exc, settings)


def _on_shadow_mode_changed(self, context):
    """Discard a preview whenever its selected shadow-generation mode changes."""
    _remove_shadow_preview_for_settings(self, context)


def _on_export_mode_changed(self, context):
    """Apply the preset default and hide previews tied to the previous preset."""
    _remove_shadow_preview_for_settings(self, context)
    try:
        self.shadow_mode = (
            "ALPHA_BASED"
            if str(self.export_mode) == "UNIT_MONSTER_VIDZ"
            else "NONE"
        )
    except Exception as exc:
        _log_property_exception("VID shadow-mode preset default update", exc, self)


def register_shadow_preview_frame_handler():
    """Discard current-frame previews when the user changes the timeline frame."""
    global _SHADOW_PREVIEW_FRAME_HANDLER
    import bpy
    from bpy.app.handlers import persistent

    if _SHADOW_PREVIEW_FRAME_HANDLER is None:
        @persistent
        def _handler(scene, *_args):
            try:
                from .render.silhouette_preview import find_shadow_preview, remove_shadow_preview
                preview = find_shadow_preview(scene)
                if preview is not None:
                    settings = getattr(scene, "locoland_vid_export", None)
                    mode = str(getattr(settings, "shadow_mode", "NONE")) if settings is not None else "NONE"
                    preview_mode = str(preview.get("locoland_vid_shadow_preview_mode", "SILHOUETTE"))
                    built_frame = int(preview.get("locoland_vid_shadow_preview_frame", -1))
                    if mode == "NONE" or mode != preview_mode or built_frame != int(scene.frame_current):
                        remove_shadow_preview(scene)
            except Exception:
                pass
        _SHADOW_PREVIEW_FRAME_HANDLER = _handler

    handlers = bpy.app.handlers.frame_change_post
    if _SHADOW_PREVIEW_FRAME_HANDLER not in handlers:
        handlers.append(_SHADOW_PREVIEW_FRAME_HANDLER)


def unregister_shadow_preview_frame_handler():
    """Unregister the current-frame preview invalidation handler."""
    global _SHADOW_PREVIEW_FRAME_HANDLER
    try:
        import bpy
        if _SHADOW_PREVIEW_FRAME_HANDLER in bpy.app.handlers.frame_change_post:
            bpy.app.handlers.frame_change_post.remove(_SHADOW_PREVIEW_FRAME_HANDLER)
    except Exception:
        pass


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
            except Exception as exc:
                _log_property_exception("Blender FPS to VID Frame Speed synchronization", exc, settings)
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


def register_rig_sync():
    """Register the bidirectional camera/Sun rig synchronization handler."""
    global _RIG_SYNC_HANDLER
    import bpy
    from bpy.app.handlers import persistent

    if _RIG_SYNC_HANDLER is None:
        @persistent
        def _handler(scene, depsgraph):
            settings = getattr(scene, "locoland_vid_export", None)
            if settings is None:
                return
            try:
                from .scene_setup import is_locoland_rig_sync_active
                if bool(settings.export_busy) or is_locoland_rig_sync_active(scene):
                    return
            except Exception:
                if bool(getattr(settings, "export_busy", False)):
                    return
            try:
                from .scene_setup import sync_locoland_settings_from_rig
                sync_locoland_settings_from_rig(scene)
            except Exception as exc:
                from .diagnostics import log_script_exception
                log_script_exception("Bidirectional camera/light rig synchronization", exc, settings)

        _RIG_SYNC_HANDLER = _handler

    handlers = bpy.app.handlers.depsgraph_update_post
    if _RIG_SYNC_HANDLER not in handlers:
        handlers.append(_RIG_SYNC_HANDLER)
    try:
        from .scene_setup import scene_has_locoland_rig, remember_locoland_rig_sync_snapshot
        for scene in bpy.data.scenes:
            settings = getattr(scene, "locoland_vid_export", None)
            if settings is not None:
                # Older builds stored the re-entry guard as a persistent custom
                # property. A saved True value could disable all future updates;
                # the current build uses an in-memory per-scene lock instead.
                try:
                    if "_locoland_rig_syncing" in settings:
                        del settings["_locoland_rig_syncing"]
                except Exception:
                    pass
            if scene_has_locoland_rig(scene):
                remember_locoland_rig_sync_snapshot(scene)
    except Exception as exc:
        from .diagnostics import log_script_exception
        log_script_exception("Initialize camera/light rig synchronization", exc)


def unregister_rig_sync():
    """Unregister the camera/Sun synchronization handler and its snapshots."""
    global _RIG_SYNC_HANDLER
    try:
        import bpy
        if _RIG_SYNC_HANDLER in bpy.app.handlers.depsgraph_update_post:
            bpy.app.handlers.depsgraph_update_post.remove(_RIG_SYNC_HANDLER)
    except Exception:
        pass
    try:
        from .scene_setup import forget_locoland_rig_sync_snapshot
        forget_locoland_rig_sync_snapshot()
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
        try:
            if self.render_size_preset != "CUSTOM":
                w, h = self.render_size_preset.split("x", 1)
                self.render_width = int(w)
                self.render_height = int(h)
            _apply_render_size(self, context)
        except Exception as exc:
            _log_property_exception("Render size preset update", exc, self)
            raise

    def _on_render_size_changed(self, context):
        try:
            if self.render_size_preset != "CUSTOM":
                expected = self.render_size_preset.split("x", 1)
                if int(expected[0]) != int(self.render_width) or int(expected[1]) != int(self.render_height):
                    self.render_size_preset = "CUSTOM"
            _apply_render_size(self, context)
        except Exception as exc:
            _log_property_exception("Render resolution update", exc, self)
            raise

    def _on_mesh_changed(self, context):
        """Keep output resolution aligned with the selected Locoland shape hint."""
        try:
            _apply_render_size(self, context)
        except Exception as exc:
            _log_property_exception("Shape hint resolution update", exc, self)
            raise

    def _on_pf_changed(self, context):
        """Apply the render size when a fixed palette profile is selected."""
        try:
            _apply_render_size(self, context)
        except Exception as exc:
            _log_property_exception("Pixel format resolution update", exc, self)
            raise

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
        except Exception as exc:
            _log_property_exception("VID Frame Speed to Blender FPS synchronization", exc, self)
        finally:
            try:
                self["_fps_syncing"] = False
            except Exception:
                pass

    def _rig_context_for_settings(self, context):
        """Resolve the Scene that owns this PropertyGroup, not a stale UI context."""
        scene = None
        try:
            owner = getattr(self, "id_data", None)
            if owner is not None and hasattr(owner, "render") and hasattr(owner, "collection"):
                scene = owner
        except Exception:
            scene = None
        if scene is None:
            scene = getattr(context, "scene", None) if context is not None else None
        if scene is None:
            return None

        if context is not None and getattr(context, "scene", None) == scene and getattr(context, "view_layer", None) is not None:
            return context

        # Update callbacks can be invoked from contexts without an active area or
        # with a different scene. Rig application only needs the owning scene and
        # one of its view layers, so build a minimal deterministic context.
        try:
            view_layer = getattr(scene.view_layers, "active", None)
            if view_layer is None and len(scene.view_layers):
                view_layer = scene.view_layers[0]
            if view_layer is None:
                import bpy
                if bpy.context.scene == scene:
                    view_layer = bpy.context.view_layer
            if view_layer is None:
                raise RuntimeError("The scene has no available view layer")
            from types import SimpleNamespace
            return SimpleNamespace(scene=scene, view_layer=view_layer)
        except Exception as exc:
            from .diagnostics import log_script_exception
            log_script_exception("Resolve scene for camera/light settings synchronization", exc, self)
            return None

    def _is_rig_syncing(self, scene=None):
        try:
            from .scene_setup import is_locoland_rig_sync_active
            owner = scene or getattr(self, "id_data", None)
            return is_locoland_rig_sync_active(owner)
        except Exception:
            return False

    def _on_camera_setting_changed(self, context):
        """Apply edited camera settings immediately to the owning scene's rig."""
        rig_context = _rig_context_for_settings(self, context)
        if rig_context is None or _is_rig_syncing(self, rig_context.scene):
            return
        try:
            from .scene_setup import scene_has_locoland_rig, apply_locoland_camera_rig, remember_locoland_rig_sync_snapshot
            if not scene_has_locoland_rig(rig_context.scene):
                return
            from .scene_setup import set_locoland_rig_sync_active
            set_locoland_rig_sync_active(rig_context.scene, True)
            apply_locoland_camera_rig(rig_context)
            remember_locoland_rig_sync_snapshot(rig_context.scene)
        except Exception as exc:
            from .diagnostics import log_script_exception
            log_script_exception("Camera settings to rig synchronization", exc, self)
        finally:
            try:
                from .scene_setup import set_locoland_rig_sync_active
                set_locoland_rig_sync_active(rig_context.scene, False)
            except Exception:
                pass

    def _on_lighting_setting_changed(self, context):
        """Apply edited Sun settings immediately to the owning scene's rig."""
        rig_context = _rig_context_for_settings(self, context)
        if rig_context is None or _is_rig_syncing(self, rig_context.scene):
            return
        try:
            from .scene_setup import scene_has_locoland_rig, apply_locoland_lighting, remember_locoland_rig_sync_snapshot
            if not scene_has_locoland_rig(rig_context.scene):
                return
            from .scene_setup import set_locoland_rig_sync_active
            set_locoland_rig_sync_active(rig_context.scene, True)
            apply_locoland_lighting(rig_context)
            remember_locoland_rig_sync_snapshot(rig_context.scene)
        except Exception as exc:
            from .diagnostics import log_script_exception
            log_script_exception("Light settings to rig synchronization", exc, self)
        finally:
            try:
                from .scene_setup import set_locoland_rig_sync_active
                set_locoland_rig_sync_active(rig_context.scene, False)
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
            from .diagnostics import log_script_exception
            log_script_exception("Camera background image update", exc, self)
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
        export_mode: EnumProperty(name="Export Preset", items=enum_items_export_modes(), default="UNIT_MONSTER_VIDZ", description="Choose one of the two supported Locoland VID sprite formats.", update=_on_export_mode_changed)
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
        shadow_mode: EnumProperty(
            name="VID Shadow Mode",
            items=(
                ("NONE", "None", "Do not generate or write VID shadow points", 0),
                ("ALPHA_BASED", "Alpha-Based", "Generate reliable shadow points from validated rendered Alpha, Position and Depth buffers", 1),
                ("SHADOW_VOLUME", "Shadow Volume", "Extract silhouette edges from evaluated source geometry; a simplified Shadowcaster is recommended for dense models", 2),
                ("SILHOUETTE", "Silhouette", "Render the cast shadow, vectorize its outline and resolve 3D surface points with rays", 3),
            ),
            default="ALPHA_BASED",
            description="Select how VID shadow points are generated",
            update=_on_shadow_mode_changed,
        )
        shadowcaster_object: PointerProperty(
            name="Shadowcaster Object", type=bpy.types.Object,
            description="Optional simplified shadow source. Alpha-Based renders it in an isolated Position/Depth pass; Shadow Volume extracts evaluated geometry; Silhouette renders its cast shadow and resolves surface points by ray casting.",
        )
        render_size_preset: EnumProperty(name="VID Size", items=size_items, default="120x120", update=_on_size_preset_changed)
        render_width: IntProperty(name="Width", default=120, min=1, max=4096, update=_on_render_size_changed)
        render_height: IntProperty(name="Height", default=120, min=1, max=4096, update=_on_render_size_changed)
        output_path: StringProperty(name="Output VID", default="", subtype="FILE_PATH", description="Required. Choose the target .vid file before export; no implicit render_temp.vid fallback is used.")
        render_before_export: BoolProperty(name="Render before export", default=True)
        hide_render_window: BoolProperty(
            name="Hide Render Window", default=True,
            description="Hide Blender's separate render window. Turn this off to display it; showing the window adds UI overhead.",
        )
        visual_render_window: BoolProperty(
            name="Legacy Render Window Visibility", default=False, options={"HIDDEN"},
            description="Compatibility field from older releases; the v1.2.0 UI uses Hide Render Window.",
        )
        animation_overwrite_output: BoolProperty(name="Overwrite Output VID", default=True, description="Replace the selected output VID after the complete animation has rendered")
        camera_ortho_scale: FloatProperty(name="Zoom", default=5.0, min=0.01, max=1000.0, soft_min=1.0, soft_max=10.0, description="Orthographic scale. Smaller value zooms in and increases projected sprite size", update=_on_camera_setting_changed)
        camera_distance: FloatProperty(name="Distance", default=176.0, min=0.01, max=1000.0, soft_min=1.0, soft_max=250.0, description="Camera local distance from target along -Y", update=_on_camera_setting_changed)
        camera_height: FloatProperty(name="Height", default=176.0, min=-1000.0, max=1000.0, soft_min=0.0, soft_max=250.0, description="Camera local height. Higher values show more top/isometric view", update=_on_camera_setting_changed)
        camera_target_z: FloatProperty(name="Target Z", default=0.0, min=-1000.0, max=1000.0, soft_min=-2.0, soft_max=5.0, description="Camera target height inside the Locoland camera pivot", update=_on_camera_setting_changed)
        camera_shift_x: FloatProperty(name="Frame X", default=0.0, min=-2.0, max=2.0, soft_min=-0.25, soft_max=0.25, description="Camera frame horizontal anchor. Use only for matching original Max/VidViewer sprite placement without moving the model", update=_on_camera_setting_changed)
        camera_shift_y: FloatProperty(name="Frame Y", default=0.0, min=-2.0, max=2.0, soft_min=-0.25, soft_max=0.25, description="Camera frame vertical anchor. Use only for matching original Max/VidViewer sprite placement without moving the model", update=_on_camera_setting_changed)
        camera_yaw_offset_deg: FloatProperty(name="Yaw Offset", default=0.0, min=-360.0, max=360.0, soft_min=-45.0, soft_max=45.0, description="Base camera-pivot Z rotation in degrees before direction macros rotate it", update=_on_camera_setting_changed)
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
        # The Sun Shadows checkbox maps directly to the Sun datablock's use_shadow.
        lighting_direct_location: FloatVectorProperty(
            name="Position", size=3, default=(-100.0, -100.0, 188.694), subtype="XYZ",
            description="Sun position in camera-pivot local coordinates",
            update=_on_lighting_setting_changed,
        )
        lighting_direct_target: FloatVectorProperty(
            name="Aim At", size=3, default=(0.0, 0.0, 0.0), subtype="XYZ",
            description="Point the Sun aims at in camera-pivot local coordinates",
            update=_on_lighting_setting_changed,
        )
        lighting_direct_energy: FloatProperty(
            name="Strength", default=5.0, min=0.0, max=20.0,
            soft_min=0.0, soft_max=8.0,
            description="Energy of the single Locoland Sun light",
            update=_on_lighting_setting_changed,
        )
        lighting_direct_angle: FloatProperty(
            name="Angle", default=math.radians(2.5), min=0.0, max=math.pi,
            soft_min=0.0, soft_max=math.radians(20.0), subtype="ANGLE",
            unit="ROTATION", precision=1,
            description="Sun angular size in degrees; larger values produce softer shadows",
            update=_on_lighting_setting_changed,
        )
        lighting_direct_shadow: BoolProperty(
            name="Sun Shadows", default=True,
            description="Enable or disable shadows on the Locoland Sun light",
            update=_on_lighting_setting_changed,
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

    def _migrate_untouched_v130_defaults(settings):
        """Promote old untouched calibration values once, preserving later edits."""
        migration_key = "_locoland_v130_default_calibration_migrated"
        try:
            if bool(settings.get(migration_key, False)):
                return
        except Exception:
            pass

        try:
            if abs(float(settings.camera_height) - 76.0406) < 1.0e-4:
                settings.camera_height = 176.0
            if abs(float(settings.camera_distance) - 64.9448) < 1.0e-4:
                settings.camera_distance = 176.0
        except Exception as migration_exc:
            _log_property_exception("Camera default migration", migration_exc, settings)

        try:
            location = tuple(float(value) for value in settings.lighting_direct_location)
            old_positions = (
                (-0.49, -0.35, 0.80),
                (-1.35, -4.95, 8.10),
            )
            if any(
                len(location) == 3 and all(abs(a - b) < 1.0e-4 for a, b in zip(location, old))
                for old in old_positions
            ):
                settings.lighting_direct_location = (-100.0, -100.0, 188.694)
        except Exception as migration_exc:
            _log_property_exception("Sun-position default migration", migration_exc, settings)

        try:
            settings[migration_key] = True
        except Exception:
            pass

    # Migrate the former Scene pointer-property key once. This keeps scene files
    # created by older AS1-named builds usable without retaining the old API.
    legacy_pointer_key = "as1_vid_export"
    for scene in getattr(bpy.data, "scenes", []):
        try:
            current = scene.locoland_vid_export
            # Older releases exposed the inverse "Render Window" toggle. Keep
            # its saved choice when upgrading to the v1.2.0 "Hide Render Window"
            # checkbox; new/unsaved scenes retain the new default (enabled).
            try:
                saved_keys = set(current.keys())
                if "hide_render_window" not in saved_keys and "visual_render_window" in saved_keys:
                    current.hide_render_window = not bool(current.get("visual_render_window", False))
            except Exception as migration_exc:
                _log_property_exception("Render-window preference migration", migration_exc, current)

            legacy = scene.get(legacy_pointer_key)
            try:
                saved_keys = set(current.keys())
                legacy_keys = set(legacy.keys()) if legacy else set()
                if "shadow_mode" not in saved_keys:
                    if "shadow_points_enabled" in saved_keys:
                        current.shadow_mode = (
                            "ALPHA_BASED" if bool(current.get("shadow_points_enabled")) else "NONE"
                        )
                    elif "shadow_points_enabled" in legacy_keys:
                        current.shadow_mode = (
                            "ALPHA_BASED" if bool(legacy.get("shadow_points_enabled")) else "NONE"
                        )
                    else:
                        saved_mode = legacy.get("export_mode", current.export_mode) if legacy else current.export_mode
                        current.shadow_mode = (
                            "ALPHA_BASED"
                            if str(saved_mode) in {"UNIT_MONSTER_VIDZ", "UNIT", "OBJECT_WITH_Z"}
                            else "NONE"
                        )
                try:
                    if "shadow_points_enabled" in current.keys():
                        del current["shadow_points_enabled"]
                except Exception:
                    pass
            except Exception as migration_exc:
                _log_property_exception("VID shadow-mode preference migration", migration_exc, current)
            if not legacy:
                _migrate_untouched_v130_defaults(current)
                continue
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
            try:
                if "hide_render_window" not in legacy.keys() and "visual_render_window" in legacy.keys():
                    current.hide_render_window = not bool(legacy.get("visual_render_window", False))
            except Exception as migration_exc:
                _log_property_exception("Legacy render-window preference migration", migration_exc, current)
            # Promote untouched pre-Locoland defaults to the current developer
            # defaults, while preserving any user-customized values.
            old_target = tuple(float(v) for v in getattr(current, "lighting_direct_target", ()))
            if len(old_target) == 3 and all(abs(a - b) < 1.0e-5 for a, b in zip(old_target, (0.0, -0.18, 0.66))):
                current.lighting_direct_target = (0.0, 0.0, 0.0)
            if abs(float(getattr(current, "lighting_direct_energy", 5.0)) - 3.10) < 1.0e-5:
                current.lighting_direct_energy = 5.0
            _migrate_untouched_v130_defaults(current)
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
