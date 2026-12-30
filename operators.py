# SPDX-License-Identifier: MIT
import os
import time


def _log_script_exception(operation, exc, settings=None):
    """Send the full script traceback to Blender's system console."""
    from .diagnostics import log_script_exception
    return log_script_exception(operation, exc, settings)


def _abspath(context, path: str) -> str:
    import bpy
    raw = str(path or "").strip()
    if not raw:
        return ""
    return bpy.path.abspath(raw)


def _is_unselected_output_path(raw_path: str) -> bool:
    raw = str(raw_path or "").strip().replace("\\", "/")
    return raw in {"", "render_temp.vid", "//render_temp.vid"}


def _output_path_warning_message(label: str = "Output VID") -> str:
    return f"{label} is not selected. Choose a .vid file before export."


def _warn_output_path_not_selected(settings, operator, label: str = "Output VID") -> None:
    msg = _output_path_warning_message(label)
    try:
        settings.last_status = msg
    except Exception:
        pass
    try:
        operator.report({"WARNING"}, msg)
    except Exception:
        pass


def _require_output_path_selected(context, settings, operator, *, prop_name: str = "output_path", label: str = "Output VID") -> str:
    """Return an absolute output path and persist .vid when no extension was typed."""
    raw = str(getattr(settings, prop_name, "") or "").strip()
    if _is_unselected_output_path(raw):
        _warn_output_path_not_selected(settings, operator, label)
        return ""

    # Keep Blender-relative paths (//...) relative in the UI, but make the
    # extension explicit before preflight, logging and writer invocation.
    normalized = raw.replace("\\", "/")
    basename = normalized.rsplit("/", 1)[-1]
    _root, extension = os.path.splitext(basename)
    if not extension or extension == ".":
        if normalized.endswith("."):
            normalized = normalized[:-1]
        normalized += ".vid"
        try:
            setattr(settings, prop_name, normalized)
        except Exception:
            pass
    return _abspath(context, normalized)


def _preflight_or_report(context, settings, operator, path: str, *, operation: str, needs_camera: bool = True) -> bool:
    try:
        _production_preflight(context, settings, path, operation=operation, needs_camera=needs_camera)
        return True
    except Exception as exc:
        _log_script_exception(f"{operation} preflight", exc, settings)
        msg = str(exc)
        try:
            settings.last_status = msg
        except Exception:
            pass
        try:
            operator.report({"WARNING"}, msg)
        except Exception:
            pass
        return False


def _compact_status_message(message: str, limit: int = 68) -> str:
    text = " ".join(str(message or "").replace("\t", " ").split())
    if ";" in text:
        text = text.split(";", 1)[0].strip()
    replacements = (
        ("Export role applied:", "Preset applied:"),
    )
    for a, b in replacements:
        text = text.replace(a, b).strip()
    return text if len(text) <= limit else text[:max(0, limit - 1)] + "…"


def _append_log(settings, message: str) -> None:
    stamp = time.strftime("%H:%M:%S")
    line = f"[{stamp}] {message}"
    try:
        settings.last_status = _compact_status_message(message)
        old = getattr(settings, "render_log", "") or ""
        new = (old + "\n" + line).strip()
        if len(new) > 7900:
            new = new[-7900:]
        settings.render_log = new
    except Exception:
        pass


def _begin_export_progress(context, settings, label: str, total: int = 1, note: str = "") -> None:
    from .progress import begin_task
    begin_task(context, settings, label, total=total, note=note)


def _update_export_progress(context, settings, current: int, total: int | None = None, note: str = "") -> None:
    from .progress import update_task
    update_task(context, settings, current, total=total, note=note)


def _end_export_progress(context, settings, *, success: bool = True, note: str = "") -> None:
    from .progress import end_task
    end_task(context, settings, success=success, note=note)



def _verify_vid_output_written(settings, result) -> None:
    """Fail loudly if the writer returned successfully but the final VID is absent."""
    path = getattr(result, "path", "") or ""
    if not path:
        raise RuntimeError("VID writer returned an empty output path")
    if not os.path.exists(path):
        raise RuntimeError(f"VID writer finished but output file is missing: {path}")
    size = os.path.getsize(path)
    if size <= 0:
        raise RuntimeError(f"VID writer produced an empty output file: {path}")
    _append_log(settings, f"Output VID verified: path={path}; bytes={size}")



def _production_preflight(context, settings, path: str, *, operation: str, needs_camera: bool = True) -> None:
    from .production_report import ensure_single_export_preflight
    result = ensure_single_export_preflight(context, settings, path, operation=operation, needs_camera=needs_camera)
    for warning in result.warnings:
        _append_log(settings, "Preflight warning: " + warning)









class LocolandVID_OT_setup_scene:
    bl_idname = "locoland.setup_scene"
    bl_label = "Setup Scene"
    bl_description = "Create the standard Locoland camera and Sun rig and configure the scene for export"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context):
        try:
            from .scene_setup import scene_has_locoland_rig
            return context.scene is not None and not scene_has_locoland_rig(context.scene)
        except Exception:
            return context.scene is not None

    def execute(self, context):
        settings = getattr(context.scene, "locoland_vid_export", None)
        try:
            from .scene_setup import setup_locoland_scene
            info = setup_locoland_scene(context)
            if settings is not None:
                _append_log(settings, "Scene setup complete: Cycles, transparent film, Standard view transform, Locoland camera and Sun rig created")
            self.report({"INFO"}, "Locoland scene is ready")
        except Exception as exc:
            _log_script_exception("Setup Scene", exc, settings)
            if settings is not None:
                _append_log(settings, f"Setup Scene failed: {exc}")
            self.report({"ERROR"}, f"Setup Scene failed: {exc}")
            return {"CANCELLED"}
        return {"FINISHED"}


class LocolandVID_OT_reset_light:
    bl_idname = "locoland.reset_light"
    bl_label = "Reset Sun"
    bl_description = "Restore the developer-specified default Sun position, aim, strength and angle"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        settings = context.scene.locoland_vid_export
        try:
            from .scene_setup import (
                DEFAULT_SUN_SETTINGS, apply_locoland_lighting,
                remember_locoland_rig_sync_snapshot, set_locoland_rig_sync_active,
            )
            set_locoland_rig_sync_active(context.scene, True)
            try:
                for name, value in DEFAULT_SUN_SETTINGS.items():
                    setattr(settings, name, value)
            finally:
                set_locoland_rig_sync_active(context.scene, False)
            apply_locoland_lighting(context)
            remember_locoland_rig_sync_snapshot(context.scene)
            _append_log(settings, "Sun reset to Locoland defaults: Strength 5, white, position (-100.0, -100.0, 188.694), Angle 2.5°")
            self.report({"INFO"}, "Sun reset to defaults")
        except Exception as exc:
            _log_script_exception("Reset Sun", exc, settings)
            _append_log(settings, f"Reset Sun failed: {exc}")
            self.report({"ERROR"}, f"Reset Sun failed: {exc}")
            return {"CANCELLED"}
        return {"FINISHED"}


class LocolandVID_OT_reset_camera:
    bl_idname = "locoland.reset_camera"
    bl_label = "Reset Camera"
    bl_description = "Restore the standard Locoland camera height, distance, target and framing"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        settings = context.scene.locoland_vid_export
        try:
            from .scene_setup import (
                DEFAULT_CAMERA_SETTINGS, apply_locoland_camera_rig, apply_camera_background,
                remember_locoland_rig_sync_snapshot, set_locoland_rig_sync_active,
            )
            set_locoland_rig_sync_active(context.scene, True)
            try:
                for name, value in DEFAULT_CAMERA_SETTINGS.items():
                    setattr(settings, name, value)
            finally:
                set_locoland_rig_sync_active(context.scene, False)
            info = apply_locoland_camera_rig(context)
            remember_locoland_rig_sync_snapshot(context.scene)
            apply_camera_background(context, getattr(settings, "camera_background_image", None))
            _append_log(settings, "Camera reset to Locoland defaults")
            self.report({"INFO"}, "Camera reset to defaults")
        except Exception as exc:
            _log_script_exception("Reset Camera", exc, settings)
            _append_log(settings, f"Reset Camera failed: {exc}")
            self.report({"ERROR"}, f"Reset Camera failed: {exc}")
            return {"CANCELLED"}
        return {"FINISHED"}


class LocolandVID_OT_apply_export_preset:
    bl_idname = "locoland.apply_export_preset"
    bl_label = "Apply Export Preset"
    bl_description = "Apply the selected Locoland VID export preset"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        s = context.scene.locoland_vid_export
        try:
            from .export_modes import apply_export_mode
            preset = apply_export_mode(s, getattr(s, "export_mode", "UNIT_MONSTER_VIDZ"))
            _append_log(s, f"Export preset applied: {preset.label}")
            self.report({"INFO"}, f"Export preset applied: {preset.label}")
        except Exception as exc:
            _log_script_exception("Apply export preset", exc, s)
            _append_log(s, f"Apply export role failed: {exc}")
            self.report({"ERROR"}, f"Apply export role failed: {exc}")
            return {"CANCELLED"}
        return {"FINISHED"}



class LocolandVID_OT_load_camera_background:
    bl_idname = "locoland.load_camera_background"
    bl_label = "Load Background Image"
    bl_description = "Load an image file and assign it as the viewport-only camera background reference"
    bl_options = {"REGISTER", "UNDO"}

    def invoke(self, context, event):
        import bpy
        self.filepath = ""
        context.window_manager.fileselect_add(self)
        return {"RUNNING_MODAL"}

    def execute(self, context):
        import bpy
        settings = context.scene.locoland_vid_export
        path = bpy.path.abspath(str(getattr(self, "filepath", "") or "").strip())
        if not path or not os.path.isfile(path):
            self.report({"WARNING"}, "Choose a valid image file")
            return {"CANCELLED"}
        try:
            image = bpy.data.images.load(path, check_existing=True)
            # Assigning the PointerProperty triggers the existing update callback,
            # which applies the native Camera Background Image when a camera exists.
            settings.camera_background_image = image
            if getattr(context.scene, "camera", None) is None:
                _append_log(
                    settings,
                    f"Background image loaded: {os.path.basename(path)}; apply a camera to display it",
                )
                self.report({"INFO"}, "Background image loaded; apply a camera to display it")
            else:
                # Re-apply explicitly as an idempotent safeguard: assigning the
                # same already-selected Image datablock does not necessarily fire
                # a PointerProperty update callback in Blender.
                from .scene_setup import apply_camera_background
                apply_camera_background(context, image)
                _append_log(settings, f"Camera background image loaded: {os.path.basename(path)}")
                self.report({"INFO"}, "Camera background image loaded")
        except Exception as exc:
            _log_script_exception("Load camera background image", exc, settings)
            _append_log(settings, f"Load background image failed: {exc}")
            self.report({"ERROR"}, f"Load background image failed: {exc}")
            return {"CANCELLED"}
        return {"FINISHED"}


class LocolandVID_OT_center_object_to_scene:
    bl_idname = "locoland.center_object_to_scene"
    bl_label = "Center Object To Scene"
    bl_description = "Move the current single-scene model so its bounding box center is on scene origin and its bottom rests on Z=0. Does not move or fit the camera."
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        try:
            from .scene_setup import center_objects_to_origin, exportable_objects
            s = context.scene.locoland_vid_export
            # Prefer the Locoland export-model collection / model root.
            # If no imported model collection exists, fall back to selected renderable objects.
            objs = exportable_objects(context, selected_only=False)
            if not objs:
                objs = exportable_objects(context, selected_only=True)
            if not objs:
                self.report({"WARNING"}, "No model objects found to center")
                _append_log(s, "Center Object To Scene failed: no model objects found")
                return {"CANCELLED"}
            old_center, size = center_objects_to_origin(objs)
            context.view_layer.update()
            report = ""
            msg = (
                f"Centered model to scene: objects={len(objs)}, old_center="
                f"({old_center.x:.3f}, {old_center.y:.3f}, {old_center.z:.3f}), "
                f"size={size.x:.3f}/{size.y:.3f}/{size.z:.3f}; rotation/scale/parents/camera unchanged"
            )
            _append_log(s, msg)
            self.report({"INFO"}, _compact_status_message(msg))
        except Exception as exc:
            try:
                center_settings = context.scene.locoland_vid_export
            except Exception:
                center_settings = None
            _log_script_exception("Center Object To Scene", exc, center_settings)
            try:
                _append_log(center_settings, f"Center Object To Scene failed: {exc}")
            except Exception:
                pass
            self.report({"ERROR"}, f"Center Object To Scene failed: {exc}")
            return {"CANCELLED"}
        return {"FINISHED"}


def _ensure_supported_baseline_format(settings):
    """Apply the selected Locoland profile before starting the render."""
    from .export_modes import apply_export_mode, canonical_export_mode_key
    apply_export_mode(settings, canonical_export_mode_key(getattr(settings, "export_mode", "")))


def _locoland_should_capture_z_words(settings) -> bool:
    """Return whether the selected Locoland profile writes inline VID-Z words."""
    return (
        str(getattr(settings, "writer_mode", "")) == "OBJECT_PSEUDO3D"
        and bool(getattr(settings, "zbuffer", False))
    )


def _locoland_shadow_mode(settings) -> str:
    """Return the selected VID shadow generator, with legacy-scene fallback."""
    mode = str(getattr(settings, "shadow_mode", "") or "").upper()
    if mode in {"NONE", "SHADOW_VOLUME", "ALPHA_BASED", "SILHOUETTE"}:
        return mode
    # Compatibility for settings objects created by older add-on versions.
    return "ALPHA_BASED" if bool(getattr(settings, "shadow_points_enabled", False)) else "NONE"


def _locoland_shadow_points_enabled(settings) -> bool:
    """Return whether the selected mode writes VID shadow points."""
    return _locoland_shadow_mode(settings) != "NONE"


def _locoland_should_capture_main_position(settings) -> bool:
    """Capture Position for inline VID-Z or Alpha-Based without a Shadowcaster."""
    return _locoland_should_capture_z_words(settings) or (
        _locoland_shadow_mode(settings) == "ALPHA_BASED"
        and getattr(settings, "shadowcaster_object", None) is None
    )


def _locoland_alpha_threshold(settings) -> int:
    """Return the alpha cutoff defined by the selected export preset."""
    from .vid.constants import alpha_threshold_for_settings
    return alpha_threshold_for_settings(settings)


def _locoland_has_visible_alpha(rgba, settings=None) -> bool:
    """Return whether the captured image contains pixels retained by the VID preset."""
    threshold = _locoland_alpha_threshold(settings)
    return any(int(rgba[offset]) > threshold for offset in range(3, len(rgba), 4))


def _locoland_begin_shadowcaster_exclusion(context, settings):
    """Keep the shadowcaster out of renders while making it evaluable by depsgraph.

    Geometry Nodes instances are not guaranteed to appear in the active
    dependency graph when their instancer is hidden in the viewport.  A
    shadowcaster therefore stays viewport-visible for the duration of the
    export, but is excluded from the colour render with ``hide_render``.
    Object, collection and view-layer visibility states are restored later.
    """
    shadowcaster = getattr(settings, "shadowcaster_object", None)
    if _locoland_shadow_mode(settings) == "NONE" or shadowcaster is None:
        return []

    view_layer = getattr(context, "view_layer", None)
    states = []
    object_state_ids = set()
    collection_state_ids = set()
    layer_collection_state_ids = set()

    def pointer_id(value):
        try:
            return int(value.as_pointer())
        except Exception:
            return id(value)

    def remember_object(obj):
        """Save all visibility flags for an object once."""
        key = pointer_id(obj)
        if key in object_state_ids:
            return
        object_state_ids.add(key)
        try:
            old_hide_render = bool(obj.hide_render)
            old_hide_viewport = bool(obj.hide_viewport)
            try:
                old_hide_set = bool(obj.hide_get(view_layer=view_layer))
            except TypeError:
                old_hide_set = bool(obj.hide_get())
            except Exception:
                old_hide_set = False
            states.append(("OBJECT", obj, old_hide_render, old_hide_viewport, old_hide_set))
        except ReferenceError:
            return

    def set_object_visibility(obj, *, hide_render=None, hide_viewport=None, hide_set=None):
        remember_object(obj)
        try:
            if hide_render is not None:
                obj.hide_render = bool(hide_render)
            if hide_viewport is not None:
                obj.hide_viewport = bool(hide_viewport)
            if hide_set is not None:
                try:
                    obj.hide_set(bool(hide_set), view_layer=view_layer)
                except TypeError:
                    obj.hide_set(bool(hide_set))
        except ReferenceError:
            pass

    # Include the selected object and its hierarchy.  The hierarchy is
    # important for instancers whose Geometry Nodes inputs are child objects.
    targets = []
    pending = [shadowcaster]
    seen_objects = set()
    while pending:
        obj = pending.pop()
        key = pointer_id(obj)
        if key in seen_objects:
            continue
        seen_objects.add(key)
        targets.append(obj)
        try:
            pending.extend(list(getattr(obj, "children", ())))
        except ReferenceError:
            pass

    for obj in targets:
        if getattr(obj, "type", "") in {"CAMERA", "LIGHT"}:
            continue
        # ``hide_render`` keeps the source out of the colour render.  The two
        # viewport flags are deliberately cleared so evaluated modifiers and
        # Geometry Nodes instances enter the VIEWPORT dependency graph.
        set_object_visibility(
            obj, hide_render=True, hide_viewport=False, hide_set=False
        )

    # An object can also be hidden through its collection or its active
    # LayerCollection.  Reveal the least-hidden collection path containing the
    # shadowcaster, while remembering every change for exact restoration.
    target_collection_ids = set()
    for obj in targets:
        try:
            for collection in obj.users_collection:
                target_collection_ids.add(pointer_id(collection))
        except (ReferenceError, AttributeError):
            continue

    collection_paths = {}
    if view_layer is not None and target_collection_ids:
        def walk_layer_collections(layer_collection, path):
            current_path = path + (layer_collection,)
            try:
                collection = layer_collection.collection
                collection_key = pointer_id(collection)
                if collection_key in target_collection_ids:
                    collection_paths.setdefault(collection_key, []).append(current_path)
                children = list(layer_collection.children)
            except (ReferenceError, AttributeError):
                return
            for child in children:
                walk_layer_collections(child, current_path)

        try:
            walk_layer_collections(view_layer.layer_collection, ())
        except (ReferenceError, AttributeError):
            pass

    if collection_paths:
        def path_cost(path):
            cost = 0
            for layer_collection in path:
                try:
                    if bool(layer_collection.exclude):
                        cost += 100
                    if bool(layer_collection.hide_viewport):
                        cost += 10
                    if bool(layer_collection.collection.hide_viewport):
                        cost += 10
                except ReferenceError:
                    cost += 1000
            return cost

        # A hierarchy may span several collections. Reveal one least-hidden
        # path for every collection directly containing a source object.
        paths_to_reveal = [
            min(paths, key=path_cost) for paths in collection_paths.values() if paths
        ]
        for path in paths_to_reveal:
            for layer_collection in path:
                try:
                    collection = layer_collection.collection
                    collection_key = pointer_id(collection)
                    if collection_key not in collection_state_ids and bool(collection.hide_viewport):
                        collection_state_ids.add(collection_key)
                        states.append(("COLLECTION", collection, bool(collection.hide_viewport)))
                        collection.hide_viewport = False

                    layer_key = pointer_id(layer_collection)
                    old_hide_viewport = bool(layer_collection.hide_viewport)
                    old_exclude = bool(layer_collection.exclude)
                    if (old_hide_viewport or old_exclude) and layer_key not in layer_collection_state_ids:
                        layer_collection_state_ids.add(layer_key)
                        states.append(("LAYER_COLLECTION", layer_collection, old_hide_viewport, old_exclude))

                    if old_exclude:
                        # Enabling an excluded layer collection must not add
                        # unrelated contents to the colour render. Hide all
                        # objects in that collection from rendering only.
                        try:
                            collection_objects = list(collection.all_objects)
                        except Exception:
                            collection_objects = list(getattr(collection, "objects", ()))
                        for collection_obj in collection_objects:
                            set_object_visibility(collection_obj, hide_render=True)
                        layer_collection.exclude = False
                    if old_hide_viewport:
                        layer_collection.hide_viewport = False
                except ReferenceError:
                    continue

    try:
        if view_layer is not None:
            view_layer.update()
        # Force dependency-graph refresh after changing visibility.  This is
        # especially important for Geometry Nodes instancers.
        context.evaluated_depsgraph_get()
    except Exception:
        pass
    return states


def _locoland_restore_shadowcaster_exclusion(context, states):
    """Restore object, collection and view-layer visibility after export."""
    states = list(states or ())

    # Restore objects while temporarily revealed collections are still in the
    # view layer. This keeps hide_set() valid for objects from excluded layers.
    for state in states:
        try:
            if state[0] == "OBJECT":
                _kind, obj, old_hide_render, old_hide_viewport, old_hide_set = state
                obj.hide_render = old_hide_render
                obj.hide_viewport = old_hide_viewport
                try:
                    obj.hide_set(old_hide_set, view_layer=context.view_layer)
                except TypeError:
                    obj.hide_set(old_hide_set)
                except Exception:
                    pass
            elif len(state) == 2:
                # Backward compatibility with a state tuple from an already
                # running pre-fix operator during add-on reload.
                obj, old_hide_render = state
                obj.hide_render = old_hide_render
        except (ReferenceError, RuntimeError):
            pass

    # Then restore collection and LayerCollection visibility in reverse order.
    for state in reversed(states):
        try:
            if state[0] == "COLLECTION":
                _kind, collection, old_hide_viewport = state
                collection.hide_viewport = old_hide_viewport
            elif state[0] == "LAYER_COLLECTION":
                _kind, layer_collection, old_hide_viewport, old_exclude = state
                layer_collection.hide_viewport = old_hide_viewport
                layer_collection.exclude = old_exclude
        except (ReferenceError, RuntimeError):
            pass

    try:
        context.view_layer.update()
        context.evaluated_depsgraph_get()
    except Exception:
        pass


def _locoland_once_report_callback(callback):
    """Wrap an operator report method so identical warnings appear once per export."""
    seen = set()

    def report_once(levels, message):
        key = (tuple(sorted(str(level) for level in levels)), str(message))
        if key in seen:
            return False
        seen.add(key)
        callback(levels, message)
        return True

    return report_once


def _locoland_capture_shadow_points(
    context, settings, rgba, shadow_z_words, width, height, *,
    temp_dir=None, token="frame", export_objects=None, report_callback=None,
):
    """Generate VID shadow points using geometry or validated render buffers."""
    mode = _locoland_shadow_mode(settings)
    if mode == "NONE":
        return []

    def emit_warning(message):
        should_log = True
        if report_callback is not None:
            try:
                should_log = bool(
                    report_callback({"WARNING"}, _compact_status_message(message))
                )
            except Exception:
                should_log = True
        if should_log:
            _append_log(settings, message)

    shadowcaster = getattr(settings, "shadowcaster_object", None)
    if mode == "SILHOUETTE":
        from .render.silhouette_capture import capture_silhouette_shadow_points

        if shadowcaster is not None:
            geometry_objects = [shadowcaster]
        else:
            geometry_objects = list(export_objects or ())
        points = capture_silhouette_shadow_points(
            context,
            geometry_objects,
            temp_dir=temp_dir,
            token=token,
            alpha_threshold=_locoland_alpha_threshold(settings),
            warning_callback=emit_warning,
        )
        source = "selected Shadowcaster" if shadowcaster is not None else "evaluated export objects"
        _append_log(settings, f"Silhouette generated {len(points)} point(s) from {source}")
        return points

    if mode == "SHADOW_VOLUME":
        from .vid.shadow_volume import build_shadow_points_from_scene

        # A Shadowcaster is a geometry source in Shadow Volume mode, not a
        # render proxy. Include its hierarchy (and Geometry Nodes instances
        # generated by it) while keeping it hidden from the colour render.
        geometry_objects = export_objects
        if shadowcaster is not None:
            geometry_objects = []
            pending = [shadowcaster]
            seen = set()
            while pending:
                obj = pending.pop(0)
                try:
                    pointer = obj.as_pointer()
                except ReferenceError:
                    continue
                if pointer in seen:
                    continue
                seen.add(pointer)
                geometry_objects.append(obj)
                pending.extend(list(getattr(obj, "children", ())))

        points = build_shadow_points_from_scene(
            context,
            width,
            height,
            export_objects=geometry_objects,
            warning_callback=emit_warning,
        )
        source = "selected Shadowcaster geometry" if shadowcaster is not None else "evaluated export geometry"
        _append_log(settings, f"Shadow Volume generated {len(points)} point(s) from {source}")
        return points

    # Alpha-Based keeps the validated Position/Depth path. A selected
    # Shadowcaster is rendered separately so its visibility mask and height
    # samples replace those from the regular colour object.
    shadow_rgba = rgba
    shadow_z_buffer = shadow_z_words
    shadow_width = int(width)
    shadow_height = int(height)
    if shadowcaster is not None:
        from .render.shadow_capture import capture_shadowcaster_buffers
        shadow_width, shadow_height, shadow_rgba, shadow_z_buffer, shadow_warnings = capture_shadowcaster_buffers(
            context, shadowcaster, temp_dir=temp_dir, token=token,
            alpha_threshold=_locoland_alpha_threshold(settings),
        )
        for warning in shadow_warnings:
            emit_warning(warning)
        _append_log(
            settings,
            f"Shadowcaster captured: mode={mode}; size={shadow_width}x{shadow_height}; "
            f"Validated_Position_bytes={len(shadow_z_buffer)}",
        )

    if not _locoland_has_visible_alpha(shadow_rgba, settings):
        return []
    if shadow_z_buffer is None:
        raise RuntimeError(
            "Alpha-Based requires validated Position/Depth data or a Shadowcaster Object"
        )

    from .vid.shadow_points import build_shadow_points
    points = build_shadow_points(
        shadow_width, shadow_height, shadow_rgba, shadow_z_buffer,
        alpha_threshold=_locoland_alpha_threshold(settings),
    )
    source = "Shadowcaster render" if shadowcaster is not None else "main alpha/Position buffers"
    _append_log(settings, f"Alpha-Based generated {len(points)} point(s) from {source}")
    return points



def _camera_state_copy_value(value):
    """Copy Blender vectors and matrices without duplicating referenced datablocks."""
    if value is None or isinstance(value, (str, bytes, int, float, bool)):
        return value
    if hasattr(value, "bl_rna"):
        return value
    try:
        return value.copy()
    except Exception:
        pass
    if isinstance(value, (tuple, list)):
        return tuple(value)
    try:
        return tuple(value)
    except Exception:
        return value


def _capture_camera_data_state(camera_data):
    """Capture writable scalar and vector settings from a Camera datablock."""
    if camera_data is None:
        return None
    state = {}
    try:
        properties = camera_data.bl_rna.properties
    except Exception:
        properties = ()
    for prop in properties:
        name = getattr(prop, "identifier", "")
        if not name or name == "rna_type" or getattr(prop, "is_readonly", False):
            continue
        if getattr(prop, "type", "") == "COLLECTION":
            continue
        try:
            value = getattr(camera_data, name)
            if getattr(prop, "type", "") == "POINTER":
                if name == "dof" and value is not None:
                    nested = {}
                    for nested_prop in value.bl_rna.properties:
                        nested_name = getattr(nested_prop, "identifier", "")
                        if (
                            not nested_name
                            or nested_name == "rna_type"
                            or getattr(nested_prop, "is_readonly", False)
                            or getattr(nested_prop, "type", "") == "COLLECTION"
                        ):
                            continue
                        try:
                            nested_value = getattr(value, nested_name)
                            if getattr(nested_prop, "type", "") == "POINTER":
                                nested[nested_name] = nested_value
                            elif getattr(nested_prop, "is_array", False):
                                nested[nested_name] = tuple(nested_value)
                            else:
                                nested[nested_name] = _camera_state_copy_value(nested_value)
                        except Exception:
                            pass
                    state[name] = ("NESTED", value, nested)
                else:
                    state[name] = ("VALUE", value)
            elif getattr(prop, "is_array", False):
                state[name] = ("VALUE", tuple(value))
            else:
                state[name] = ("VALUE", _camera_state_copy_value(value))
        except Exception:
            pass
    return state


def _restore_camera_data_state(camera_data, state):
    if camera_data is None or not state:
        return
    for name, entry in state.items():
        try:
            kind = entry[0]
            if kind == "NESTED":
                nested_owner = getattr(camera_data, name, None)
                if nested_owner is None:
                    continue
                for nested_name, nested_value in entry[2].items():
                    try:
                        setattr(nested_owner, nested_name, nested_value)
                    except Exception:
                        pass
            else:
                setattr(camera_data, name, entry[1])
        except Exception:
            pass


def _capture_preview_camera_state(context):
    """Capture the export-camera rig and viewport framing before preview calibration."""
    scene = context.scene
    rig_names = (
        "LocolandCameraPivot",
        "Camera (Game) render.Target",
        "Camera (Game) render",
    )
    objects = []
    seen = set()
    for name in rig_names:
        try:
            obj = scene.objects.get(name)
        except Exception:
            obj = None
        if obj is not None and obj.as_pointer() not in seen:
            objects.append(obj)
            seen.add(obj.as_pointer())
    active_camera = getattr(scene, "camera", None)
    if active_camera is not None:
        try:
            pointer = active_camera.as_pointer()
        except Exception:
            pointer = id(active_camera)
        if pointer not in seen:
            objects.append(active_camera)
            seen.add(pointer)

    object_states = []
    for obj in objects:
        values = {}
        for name in (
            "parent", "parent_type", "parent_bone", "rotation_mode",
            "location", "rotation_euler", "rotation_quaternion",
            "rotation_axis_angle", "scale", "delta_location",
            "delta_rotation_euler", "delta_rotation_quaternion", "delta_scale",
            "matrix_parent_inverse", "matrix_basis",
        ):
            try:
                values[name] = _camera_state_copy_value(getattr(obj, name))
            except Exception:
                pass
        try:
            collections = tuple(obj.users_collection)
        except Exception:
            collections = ()
        camera_data = getattr(obj, "data", None) if getattr(obj, "type", None) == "CAMERA" else None
        object_states.append({
            "object": obj,
            "values": values,
            "collections": collections,
            "camera_data": camera_data,
            "camera_data_values": _capture_camera_data_state(camera_data),
        })

    viewport_states = []
    try:
        windows = list(context.window_manager.windows)
    except Exception:
        windows = []
    for window in windows:
        screen = getattr(window, "screen", None)
        for area in getattr(screen, "areas", ()) if screen is not None else ():
            if getattr(area, "type", None) != "VIEW_3D":
                continue
            space = getattr(area, "spaces", None)
            space = getattr(space, "active", None) if space is not None else None
            region_3d = getattr(space, "region_3d", None)
            if space is None or region_3d is None:
                continue
            space_values = {}
            region_values = {}
            for name in ("lock_camera", "camera"):
                try:
                    space_values[name] = _camera_state_copy_value(getattr(space, name))
                except Exception:
                    pass
            for name in (
                "view_perspective", "view_location", "view_rotation",
                "view_distance", "view_camera_zoom", "view_camera_offset",
            ):
                try:
                    region_values[name] = _camera_state_copy_value(getattr(region_3d, name))
                except Exception:
                    pass
            viewport_states.append((space, space_values, region_3d, region_values))

    return {
        "scene_camera": active_camera,
        "objects": object_states,
        "viewports": viewport_states,
    }


def _restore_preview_camera_state(context, state):
    """Restore the original scene camera, camera-rig transforms and viewport framing."""
    if not state:
        return
    scene = context.scene
    try:
        scene.camera = state.get("scene_camera")
    except Exception:
        pass

    object_states = state.get("objects", ())
    for item in object_states:
        obj = item.get("object")
        values = item.get("values", {})
        if obj is None:
            continue
        try:
            obj.parent = values.get("parent")
        except Exception:
            pass
        for name in ("parent_type", "parent_bone", "rotation_mode"):
            if name in values:
                try:
                    setattr(obj, name, values[name])
                except Exception:
                    pass
        try:
            original_collections = item.get("collections", ())
            for collection in tuple(getattr(obj, "users_collection", ())):
                if collection not in original_collections:
                    collection.objects.unlink(obj)
            for collection in original_collections:
                if obj.name not in collection.objects:
                    collection.objects.link(obj)
        except Exception:
            pass

    for item in object_states:
        obj = item.get("object")
        values = item.get("values", {})
        if obj is None:
            continue
        for name in (
            "matrix_parent_inverse", "location", "rotation_euler",
            "rotation_quaternion", "rotation_axis_angle", "scale",
            "delta_location", "delta_rotation_euler",
            "delta_rotation_quaternion", "delta_scale", "matrix_basis",
        ):
            if name in values:
                try:
                    setattr(obj, name, values[name])
                except Exception:
                    pass
        _restore_camera_data_state(
            item.get("camera_data"), item.get("camera_data_values")
        )

    for space, space_values, region_3d, region_values in state.get("viewports", ()):
        for name, value in space_values.items():
            try:
                setattr(space, name, value)
            except Exception:
                pass
        for name, value in region_values.items():
            try:
                setattr(region_3d, name, value)
            except Exception:
                pass

    try:
        context.view_layer.update()
    except Exception:
        pass
    try:
        from .scene_setup import remember_locoland_rig_sync_snapshot
        remember_locoland_rig_sync_snapshot(scene)
    except Exception:
        pass


def _apply_locoland_camera_calibration(context, settings, direction_count: int):
    """Apply the configured Locoland camera and lighting rigs."""
    from .scene_setup import apply_locoland_camera_rig, apply_locoland_lighting
    info = apply_locoland_camera_rig(context)
    apply_locoland_lighting(context)
    _append_log(
        settings,
        f"Camera: Locoland calibration; height={settings.camera_height:.4f}; "
        f"distance={settings.camera_distance:.4f}; target_z={settings.camera_target_z:.4f}; "
        f"directions={max(1, int(direction_count or 1))}",
    )
    return info


def _alpha_edge_report(
    width: int, height: int, rgba, frame_index: int = 0, alpha_threshold: int = 0
) -> dict:
    data = bytes(rgba)
    visible = 0
    min_x = width
    min_y = height
    max_x = -1
    max_y = -1
    left = right = top = bottom = 0
    if width <= 0 or height <= 0 or len(data) < width * height * 4:
        return {"frame": frame_index, "touches_edge": False, "visible_pixels": 0, "bbox": None, "error": "invalid_rgba"}
    for y in range(height):
        row = y * width * 4
        for x in range(width):
            a = data[row + x * 4 + 3]
            if a > int(alpha_threshold):
                visible += 1
                if x < min_x: min_x = x
                if x > max_x: max_x = x
                if y < min_y: min_y = y
                if y > max_y: max_y = y
                if x == 0: left += 1
                if x == width - 1: right += 1
                if y == 0: top += 1
                if y == height - 1: bottom += 1
    touches = bool(visible and (left or right or top or bottom))
    bbox = None if not visible else (min_x, min_y, max_x, max_y)
    return {"frame": int(frame_index), "touches_edge": touches, "visible_pixels": int(visible), "bbox": bbox, "left": int(left), "right": int(right), "top": int(top), "bottom": int(bottom)}


def _warn_capture_edges(settings, edge: dict, report_fn=None):
    if edge.get("touches_edge"):
        msg = (f"Capture guard: visible alpha touches frame edge on frame {edge.get('frame', 0)} "
               f"L/R/T/B={edge.get('left',0)}/{edge.get('right',0)}/{edge.get('top',0)}/{edge.get('bottom',0)}; "
               "increase VID Size or manually adjust model/camera in the fixed template scene if clipping is intentional/visible.")
        _append_log(settings, msg)
        if report_fn is not None:
            try:
                report_fn({"WARNING"}, msg)
            except Exception:
                pass



def _render_current_rgba(
    context,
    *,
    frame_index: int = 0,
    do_render: bool = True,
    unpremultiply: bool = True,
    external_exr_dir: str | None = None,
    external_exr_prefix: str | None = None,
    temp_dir: str | None = None,
    temp_prefix: str = "color",
    alpha_threshold: int = 0,
):
    """Capture the Blender render buffer without changing scene materials."""
    from .render.capture import render_current_rgba

    width, height, rgba = render_current_rgba(
        context,
        do_render=do_render,
        unpremultiply=unpremultiply,
        external_exr_dir=external_exr_dir,
        external_exr_prefix=external_exr_prefix,
        temp_dir=temp_dir,
        temp_prefix=temp_prefix,
    )
    edge = _alpha_edge_report(
        width, height, rgba, frame_index, alpha_threshold=alpha_threshold
    )
    edge["attempt"] = 1
    edge["guard_attempt"] = 1
    edge["guard_attempts"] = 1
    edge["expanded_count"] = 0
    try:
        cam = getattr(context.scene, "camera", None)
        edge["ortho_scale"] = float(cam.data.ortho_scale) if cam is not None and hasattr(cam, "data") else None
    except Exception:
        edge["ortho_scale"] = None
    return width, height, rgba, edge







def _is_object_core_mode(settings) -> bool:
    """Return whether the selected profile renders a solid 3D object."""
    return str(getattr(settings, "writer_mode", "")) == "OBJECT_PSEUDO3D"




def _map_export_direction(settings, exported_index: int, direction_count: int) -> int:
    """Map each output view directly to its turntable direction."""
    count = max(1, int(direction_count or 1))
    return int(exported_index) % count


def _resolve_export_objects(context, settings):
    # Object 3D defaults to the core P8 REAL + ZBuffer path.  Material and
    # Normals are optional side-streams and are never forced by the export path.
    if _is_object_core_mode(settings):
        from .scene_setup import object_core_objects
        return object_core_objects(context)
    from .scene_setup import exportable_objects
    # Single-scene workflow: use the complete renderable model set.  Camera
    # Framing is not inferred from this set; it is only the export set.
    return exportable_objects(context, selected_only=False)



def _iter_direction_rig_datablocks():
    """Yield camera-rig object/data blocks whose animation can override manual turns.

    Ordinary Direction VID export renders one fixed scene frame while the
    exporter rotates the camera pivot for every direction. If a saved
    scene/template has keyframes or drivers on the camera rig, Blender evaluates
    them during render and can snap the rig back. This guard mutes animation
    only on the camera pivot and camera/target objects; model animation and all
    scene lights remain untouched.
    """
    import bpy
    from .scene_setup import get_camera_pivot
    objects = (
        get_camera_pivot(),
        bpy.data.objects.get("Camera (Game) render"),
        bpy.data.objects.get("Camera (Game) render.Target"),
    )
    seen = set()
    for obj in objects:
        if obj is None:
            continue
        name = obj.name
        for datablock in (obj, getattr(obj, "data", None)):
            if datablock is None:
                continue
            key = id(datablock)
            if key in seen:
                continue
            seen.add(key)
            yield name, datablock


def _mute_direction_rig_animation(context, settings):
    """Temporarily mute camera-rig actions/drivers for Direction VID export."""
    state = []
    muted = []
    for label, datablock in _iter_direction_rig_datablocks():
        try:
            ad = getattr(datablock, "animation_data", None)
        except Exception as exc:
            _log_script_exception(f"Read animation data for direction rig object {label}", exc, settings)
            ad = None
        if ad is None:
            continue
        item = {
            "label": label,
            "datablock": datablock,
            "action": getattr(ad, "action", None),
            "drivers": [],
            "tracks": [],
        }
        try:
            for fc in list(getattr(ad, "drivers", []) or []):
                item["drivers"].append((fc, bool(getattr(fc, "mute", False))))
                fc.mute = True
        except Exception as exc:
            _log_script_exception(f"Mute direction rig drivers for {label}", exc, settings)
        try:
            for tr in list(getattr(ad, "nla_tracks", []) or []):
                item["tracks"].append((tr, bool(getattr(tr, "mute", False))))
                tr.mute = True
        except Exception as exc:
            _log_script_exception(f"Mute direction rig NLA tracks for {label}", exc, settings)
        if item["action"] is not None:
            try:
                ad.action = None
            except Exception as exc:
                _log_script_exception(f"Mute direction rig action for {label}", exc, settings)
        if item["action"] is not None or item["drivers"] or item["tracks"]:
            state.append(item)
            muted.append(label)
    if muted:
        try:
            _append_log(settings, "Direction rig animation guard: muted camera-rig keyframes/drivers on " + ", ".join(sorted(set(muted))))
        except Exception as exc:
            _log_script_exception("Write direction-rig animation guard log", exc, settings)
        try:
            context.view_layer.update()
        except Exception as exc:
            _log_script_exception("Update depsgraph after muting direction rig animation", exc, settings)
    return state


def _restore_direction_rig_animation(state, settings=None):
    for item in reversed(state or []):
        datablock = item.get("datablock")
        if datablock is None:
            continue
        try:
            ad = getattr(datablock, "animation_data", None)
        except Exception as exc:
            _log_script_exception(f"Read animation data while restoring {item.get('label', 'rig object')}", exc, settings)
            ad = None
        if ad is None:
            continue
        try:
            ad.action = item.get("action")
        except Exception as exc:
            _log_script_exception(f"Restore camera-rig action for {item.get('label', 'rig object')}", exc, settings)
        for fc, old_mute in item.get("drivers", []):
            try:
                fc.mute = bool(old_mute)
            except Exception as exc:
                _log_script_exception(f"Restore camera-rig driver for {item.get('label', 'rig object')}", exc, settings)
        for tr, old_mute in item.get("tracks", []):
            try:
                tr.mute = bool(old_mute)
            except Exception as exc:
                _log_script_exception(f"Restore camera-rig NLA track for {item.get('label', 'rig object')}", exc, settings)







































def _begin_object_core_isolation(context, settings, objects):
    if not _is_object_core_mode(settings):
        return []
    from .scene_setup import begin_object_render_isolation
    states = begin_object_render_isolation(context, objects)
    _append_log(settings, f"Object Core isolation active: target_objects={len(objects)}, hidden_non_targets={len(states)}")
    return states


def _restore_object_core_isolation(context, states):
    if states:
        from .scene_setup import restore_object_render_isolation
        restore_object_render_isolation(context, states)


def _capture_camera_panel_settings(settings):
    """Capture the camera values shown in the Locoland export panel."""
    names = (
        "camera_height",
        "camera_distance",
        "camera_target_z",
        "camera_ortho_scale",
        "camera_shift_x",
        "camera_shift_y",
        "camera_yaw_offset_deg",
    )
    values = {}
    for name in names:
        try:
            values[name] = getattr(settings, name)
        except Exception:
            pass
    return values


def _restore_camera_panel_settings(scene, settings, state):
    """Restore camera panel values without triggering a rig recalibration."""
    if not state:
        return
    from .scene_setup import (
        remember_locoland_rig_sync_snapshot,
        set_locoland_rig_sync_active,
    )
    set_locoland_rig_sync_active(scene, True)
    try:
        for name, value in state.items():
            try:
                setattr(settings, name, value)
            except Exception:
                pass
    finally:
        set_locoland_rig_sync_active(scene, False)
    remember_locoland_rig_sync_snapshot(scene)


class LocolandVID_OT_export_current_frame:
    bl_idname = "locoland.export_current_frame"
    bl_label = "Render Current Frame to VID"
    bl_description = "Render current camera and write one Locoland HEAD+PAL+DATA VID"
    bl_options = {"REGISTER"}

    def execute(self, context):
        from .vid.writer import write_locoland_vid
        settings = context.scene.locoland_vid_export
        settings.render_log = ""
        path = _require_output_path_selected(context, settings, self)
        if not path:
            return {"CANCELLED"}
        if not _preflight_or_report(context, settings, self, path, operation="single_frame", needs_camera=True):
            return {"CANCELLED"}

        camera_state = None
        camera_panel_state = None
        try:
            # Flush any pending manual-rig or panel edits before export_busy
            # suppresses the depsgraph synchronization handler.
            from .scene_setup import sync_locoland_settings_from_rig
            sync_locoland_settings_from_rig(context.scene)
            try:
                context.view_layer.update()
            except Exception:
                pass
            camera_state = _capture_preview_camera_state(context)
            camera_panel_state = _capture_camera_panel_settings(settings)
        except Exception as exc:
            _log_script_exception("Current-frame camera state capture", exc, settings)
            self.report({"ERROR"}, f"Could not preserve the current camera state: {exc}")
            return {"CANCELLED"}

        isolation = []
        progress_started = False
        success = False
        position_session = None
        shadowcaster_states = []
        export_temp_dir = None
        try:
            from .render.temp import create_export_temp_dir
            export_temp_dir = create_export_temp_dir(path)
            _ensure_supported_baseline_format(settings)
            _begin_export_progress(context, settings, "Single frame export", 4, "Preparing scene")
            progress_started = True
            _append_log(settings, f"Export current frame started: {path}; writer_mode={getattr(settings, 'writer_mode', 'SAFE_SPRITE_BASELINE')}")
            if context.scene.camera is None:
                raise RuntimeError("Current Frame export requires an active scene camera")
            _append_log(
                settings,
                f"Current Frame camera: using active camera '{context.scene.camera.name}' as-is; "
                "export calibration is not reapplied.",
            )
            from .scene_setup import apply_locoland_render_setup
            apply_locoland_render_setup(context)
            objs = _resolve_export_objects(context, settings)
            if not objs:
                raise RuntimeError("No export objects found")
            isolation = _begin_object_core_isolation(context, settings, objs)
            shadowcaster_states = _locoland_begin_shadowcaster_exclusion(context, settings)
            _append_log(settings, "Camera framing: selected camera prepared; no per-frame recenter")
            _append_log(settings, f"Rendering current frame, size={context.scene.render.resolution_x}x{context.scene.render.resolution_y}, camera={context.scene.camera.name if context.scene.camera else 'None'}")
            needs_z = _locoland_should_capture_z_words(settings)
            needs_position = _locoland_should_capture_main_position(settings)
            needs_shadowcaster_render = (
                _locoland_shadow_mode(settings) == "ALPHA_BASED"
                and getattr(settings, "shadowcaster_object", None) is not None
            )
            if needs_position:
                from .render.depth_capture import begin_position_pass_capture
                position_session = begin_position_pass_capture(
                    context, temp_dir=export_temp_dir, token="current_frame"
                )
            _update_export_progress(context, settings, 1, 4, "Rendering color and Position passes")
            width, height, rgba, edge_report = _render_current_rgba(
                context, frame_index=0,
                do_render=(bool(settings.render_before_export) or needs_position or needs_shadowcaster_render),
                unpremultiply=not needs_position,
                external_exr_dir=(position_session.get("tmpdir") if needs_position else None),
                external_exr_prefix=(position_session.get("color_prefix") if needs_position else None),
                temp_dir=export_temp_dir,
                temp_prefix="color_current_frame",
                alpha_threshold=_locoland_alpha_threshold(settings),
            )
            _update_export_progress(context, settings, 2, 4, "Capturing payload")
            _append_log(settings, f"Render captured: {width}x{height}, bytes={len(rgba)}, attempt={edge_report.get('attempt', 1)}/{edge_report.get('guard_attempts', 1)}, auto_expand_removed=1 expanded={edge_report.get('expanded_count', 0)}")
            _warn_capture_edges(settings, edge_report, self.report)
            z_frames = None
            main_z_words = None
            main_shadow_z_words = None
            if position_session is not None:
                if _locoland_has_visible_alpha(rgba, settings):
                    from .render.depth_capture import finish_position_pass_capture
                    zres = finish_position_pass_capture(context, position_session, rgba)
                    position_session = None
                    main_z_words = zres.z_words
                    main_shadow_z_words = zres.shadow_z_words
                    for warning in zres.warnings:
                        _append_log(settings, warning)
                        self.report({"WARNING"}, _compact_status_message(warning))
                    if needs_z:
                        if main_z_words is None:
                            raise RuntimeError("Object with Z did not produce Position depth data")
                        _append_log(settings, f"Inline VID-Z captured from Position: min={zres.min_z_word}, max={zres.max_z_word}")
                        z_frames = [main_z_words]
                else:
                    from .render.depth_capture import cancel_position_pass_capture
                    cancel_position_pass_capture(position_session)
                    position_session = None
                    if needs_z:
                        z_frames = [bytes(width * height * 2)]
            shadow_frames = None
            if _locoland_shadow_points_enabled(settings):
                shadow_frames = [_locoland_capture_shadow_points(
                    context, settings, rgba, main_shadow_z_words, width, height,
                    temp_dir=export_temp_dir, token="current_frame", export_objects=objs,
                    report_callback=_locoland_once_report_callback(self.report),
                )]
            _update_export_progress(context, settings, 3, 4, "Writing VID")
            result = write_locoland_vid(
                path, settings, [rgba], width, height,
                zword_frames=z_frames, shadow_point_frames=shadow_frames,
                temp_dir=export_temp_dir,
            )
            _verify_vid_output_written(settings, result)
            for w in result.warnings:
                _append_log(settings, w)
                self.report({"WARNING"}, _compact_status_message(w))
            _append_log(settings, f"{result.message}; frames={result.frame_count}, size={result.width}x{result.height}")
            _update_export_progress(context, settings, 4, 4, "Finished")
            success = True
            self.report({"INFO"}, _compact_status_message(f"{result.message}; frames={result.frame_count}, size={result.width}x{result.height}"))
        except Exception as exc:
            _log_script_exception("Current-frame VID export", exc, settings)
            _append_log(settings, f"Export failed: {exc}")
            self.report({"ERROR"}, f"Export failed: {exc}")
            return {"CANCELLED"}
        finally:
            if position_session is not None:
                try:
                    from .render.depth_capture import cancel_position_pass_capture
                    cancel_position_pass_capture(position_session)
                except Exception as cleanup_exc:
                    _log_script_exception("Current-frame Position-session cleanup", cleanup_exc, settings)
            try:
                _locoland_restore_shadowcaster_exclusion(context, shadowcaster_states)
            except Exception as cleanup_exc:
                _log_script_exception("Current-frame shadowcaster exclusion restoration", cleanup_exc, settings)
            try:
                _restore_object_core_isolation(context, isolation)
            except Exception as cleanup_exc:
                _log_script_exception("Current-frame render isolation restoration", cleanup_exc, settings)
            try:
                _restore_preview_camera_state(context, camera_state)
            except Exception as cleanup_exc:
                _log_script_exception("Current-frame camera-rig restoration", cleanup_exc, settings)
            try:
                _restore_camera_panel_settings(context.scene, settings, camera_panel_state)
            except Exception as cleanup_exc:
                _log_script_exception("Current-frame camera panel restoration", cleanup_exc, settings)
            finally:
                if export_temp_dir:
                    from .render.temp import safe_cleanup_export_temp_dir
                    safe_cleanup_export_temp_dir(export_temp_dir, operation="Current-frame temporary directory cleanup")
            if progress_started:
                try:
                    _end_export_progress(context, settings, success=success, note=("Export finished" if success else "Export stopped"))
                except Exception as cleanup_exc:
                    _log_script_exception("Current-frame progress cleanup", cleanup_exc, settings)
        return {"FINISHED"}


class LocolandVID_OT_render_directions:
    bl_idname = "locoland.render_directions"
    bl_label = "Render Direction Sequence"
    bl_description = "Rotate the camera pivot and export 8/16/32 direction frames to one VID"
    bl_options = {"REGISTER"}

    direction_count: None

    def execute(self, context):
        from .scene_setup import get_camera_pivot, rotate_camera_pivot_for_direction
        from .vid.writer import write_locoland_vid
        settings = context.scene.locoland_vid_export
        settings.render_log = ""
        path = _require_output_path_selected(context, settings, self)
        if not path:
            return {"CANCELLED"}
        if not _preflight_or_report(context, settings, self, path, operation="directions", needs_camera=True):
            return {"CANCELLED"}
        wm = context.window_manager
        isolation = []
        shadowcaster_states = []
        progress_started = False
        success = False
        rig_anim_guard = []
        export_temp_dir = None
        try:
            from .render.temp import create_export_temp_dir
            export_temp_dir = create_export_temp_dir(path)
            _ensure_supported_baseline_format(settings)
            requested_count = int(self.direction_count)
            count = requested_count
            settings.direction = count
            _begin_export_progress(context, settings, f"Direction export ({count} dirs)", max(1, count + 1), "Preparing scene")
            progress_started = True
            _append_log(settings, f"Direction export started: directions={count}, requested={requested_count}, path={path}; writer_mode={getattr(settings, 'writer_mode', 'SAFE_SPRITE_BASELINE')}")
            _apply_locoland_camera_calibration(context, settings, count)
            from .scene_setup import apply_locoland_render_setup
            apply_locoland_render_setup(context)
            pivot = get_camera_pivot()
            base_pivot_loc = pivot.location.copy() if pivot else None
            base_pivot_rot = pivot.rotation_euler.copy() if pivot else None
            old_scene_frame = int(getattr(context.scene, "frame_current", 0))
            rig_anim_guard = _mute_direction_rig_animation(context, settings)
            # Re-apply the sampled base transform after muting rig animation so
            # render-time depsgraph evaluation cannot snap the camera back.
            if pivot and base_pivot_loc is not None:
                pivot.location = base_pivot_loc.copy()
            if pivot and base_pivot_rot is not None:
                try:
                    pivot.rotation_mode = "XYZ"
                except Exception:
                    pass
                pivot.rotation_euler = base_pivot_rot.copy()
            try:
                context.view_layer.update()
            except Exception as exc:
                _log_script_exception("Update depsgraph before direction rendering", exc, settings)
            frame_objects = _resolve_export_objects(context, settings)
            if not frame_objects:
                raise RuntimeError("No export objects found")
            # Ordinary VID direction export must rotate the camera rig, not consume
            # the timeline as animation frames. Normal Direction export always keeps
            # one scene frame and produces views by rotating the camera rig.
            fixed_scene_frame = int(getattr(context.scene, "frame_current", old_scene_frame))
            _append_log(settings, f"Direction export source: ordinary VID; fixed scene frame {fixed_scene_frame}; LocolandCameraPivot rotates for all {count} directions.")
            isolation = _begin_object_core_isolation(context, settings, frame_objects)
            shadowcaster_states = _locoland_begin_shadowcaster_exclusion(context, settings)
            frames = []
            z_frames = []
            shadow_frames = [] if _locoland_shadow_points_enabled(settings) else None
            width = height = None
            wm.progress_begin(0, count)
            shadow_warning_reporter = _locoland_once_report_callback(self.report)
            for i in range(count):
                wm.progress_update(i)
                _update_export_progress(context, settings, i, max(1, count + 1), f"Rendering direction {i + 1}/{count}")
                if pivot and base_pivot_loc is not None:
                    pivot.location = base_pivot_loc.copy()
                # Keep ordinary VID direction export on one scene frame.
                # Animation VID export has its own operator; this operator is
                # the Max-style camera turntable.
                try:
                    if int(getattr(context.scene, "frame_current", fixed_scene_frame)) != fixed_scene_frame:
                        context.scene.frame_set(fixed_scene_frame)
                except Exception as frame_exc:
                    _log_script_exception("Restore fixed frame for direction render", frame_exc, settings)
                source_di, source_count = _map_export_direction(settings, i, count), count
                rotate_camera_pivot_for_direction(context, source_di, source_count, base_rotation=base_pivot_rot)
                base_z_deg = (base_pivot_rot.z if base_pivot_rot is not None else 0.0) * 180.0 / 3.141592653589793
                angle = base_z_deg + 360.0 * source_di / max(1, source_count)
                _append_log(settings, f"Rendering direction {i + 1}/{count} from source view {source_di + 1}/{source_count}, angle={angle:.3f} deg")
                _append_log(settings, f"Camera framing: no per-direction recenter for exported dir {i + 1}/{count}")
                direction_position_session = None
                needs_z = _locoland_should_capture_z_words(settings)
                needs_position = _locoland_should_capture_main_position(settings)
                try:
                    if needs_position:
                        from .render.depth_capture import begin_position_pass_capture
                        direction_position_session = begin_position_pass_capture(
                            context, temp_dir=export_temp_dir, token=f"direction_{i + 1:03d}"
                        )
                    w, h, rgba, edge_report = _render_current_rgba(
                        context,
                        frame_index=i,
                        do_render=True,
                        unpremultiply=not needs_position,
                        external_exr_dir=(
                            direction_position_session.get("tmpdir") if needs_position else None
                        ),
                        external_exr_prefix=(
                            direction_position_session.get("color_prefix") if needs_position else None
                        ),
                        temp_dir=export_temp_dir,
                        temp_prefix=f"color_direction_{i + 1:03d}",
                        alpha_threshold=_locoland_alpha_threshold(settings),
                    )
                    _append_log(settings, f"Captured direction {i + 1}/{count}: {w}x{h}, bytes={len(rgba)}, attempt={edge_report.get('attempt', 1)}/{edge_report.get('guard_attempts', 1)}, auto_expand_removed=1 expanded={edge_report.get('expanded_count', 0)}")
                    _warn_capture_edges(settings, edge_report, self.report)
                    if width is None:
                        width, height = w, h
                    elif width != w or height != h:
                        raise RuntimeError("Render resolution changed during direction sequence")
                    frames.append(rgba)
                    main_z_words = None
                    main_shadow_z_words = None
                    if direction_position_session is not None:
                        if _locoland_has_visible_alpha(rgba, settings):
                            from .render.depth_capture import finish_position_pass_capture
                            zres = finish_position_pass_capture(context, direction_position_session, rgba)
                            direction_position_session = None
                            main_z_words = zres.z_words
                            main_shadow_z_words = zres.shadow_z_words
                            for warning in zres.warnings:
                                _append_log(settings, warning)
                                self.report({"WARNING"}, _compact_status_message(warning))
                            if needs_z:
                                if main_z_words is None:
                                    raise RuntimeError(f"Direction {i + 1} did not produce Position depth data")
                                z_frames.append(main_z_words)
                                _append_log(settings, f"Captured Position Z direction {i + 1}/{count}: min={zres.min_z_word}, max={zres.max_z_word}")
                        else:
                            from .render.depth_capture import cancel_position_pass_capture
                            cancel_position_pass_capture(direction_position_session)
                            direction_position_session = None
                            if needs_z:
                                z_frames.append(bytes(w * h * 2))
                    if shadow_frames is not None:
                        shadow_frames.append(_locoland_capture_shadow_points(
                            context, settings, rgba, main_shadow_z_words, w, h,
                            temp_dir=export_temp_dir, token=f"direction_{i + 1:03d}",
                            export_objects=frame_objects,
                            report_callback=shadow_warning_reporter,
                        ))
                finally:
                    if direction_position_session is not None:
                        try:
                            from .render.depth_capture import cancel_position_pass_capture
                            cancel_position_pass_capture(direction_position_session)
                        except Exception as cleanup_exc:
                            _log_script_exception("Direction frame Position-session cleanup", cleanup_exc, settings)
            wm.progress_update(count)
            _update_export_progress(context, settings, count, max(1, count + 1), "Writing VID")
            result = write_locoland_vid(
                path, settings, frames, width, height,
                zword_frames=(z_frames if z_frames else None),
                shadow_point_frames=shadow_frames, temp_dir=export_temp_dir,
            )
            _verify_vid_output_written(settings, result)
            for wmsg in result.warnings:
                _append_log(settings, wmsg)
                self.report({"WARNING"}, _compact_status_message(wmsg))
            _append_log(settings, f"{result.message}; directions={count}, size={width}x{height}, frames={result.frame_count}")
            _update_export_progress(context, settings, count + 1, max(1, count + 1), "Finished")
            success = True
            self.report({"INFO"}, _compact_status_message(f"{result.message}; directions={count}, size={width}x{height}"))
        except Exception as exc:
            _log_script_exception("Direction VID export", exc, settings)
            _append_log(settings, f"Direction export failed: {exc}")
            self.report({"ERROR"}, f"Direction export failed: {exc}")
            return {"CANCELLED"}
        finally:
            try:
                _locoland_restore_shadowcaster_exclusion(context, shadowcaster_states)
            except Exception as cleanup_exc:
                _log_script_exception("Direction shadowcaster exclusion restoration", cleanup_exc, settings)
            try:
                _restore_object_core_isolation(context, isolation)
            except Exception as cleanup_exc:
                _log_script_exception("Direction render isolation restoration", cleanup_exc, settings)
            try:
                _restore_direction_rig_animation(rig_anim_guard, settings)
            except Exception as cleanup_exc:
                _log_script_exception("Direction rig animation restoration", cleanup_exc, settings)
            try:
                wm.progress_end()
            except Exception as cleanup_exc:
                _log_script_exception("Direction progress cleanup", cleanup_exc, settings)
            try:
                if 'old_scene_frame' in locals():
                    context.scene.frame_set(int(old_scene_frame))
            except Exception as cleanup_exc:
                _log_script_exception("Direction scene-frame restoration", cleanup_exc, settings)
            try:
                if 'pivot' in locals() and pivot is not None:
                    if 'base_pivot_loc' in locals() and base_pivot_loc is not None:
                        pivot.location = base_pivot_loc.copy()
                    if 'base_pivot_rot' in locals() and base_pivot_rot is not None:
                        pivot.rotation_euler = base_pivot_rot.copy()
            except Exception as cleanup_exc:
                _log_script_exception("Direction camera-pivot restoration", cleanup_exc, settings)
            finally:
                if export_temp_dir:
                    from .render.temp import safe_cleanup_export_temp_dir
                    safe_cleanup_export_temp_dir(export_temp_dir, operation="Direction temporary directory cleanup")
            if progress_started:
                try:
                    _end_export_progress(context, settings, success=success, note=("Export finished" if success else "Export stopped"))
                except Exception as cleanup_exc:
                    _log_script_exception("Direction progress cleanup", cleanup_exc, settings)
        return {"FINISHED"}



class LocolandVID_OT_render_animation:
    bl_idname = "locoland.render_animation"
    bl_label = "Animation"
    bl_description = (
        "Render every Blender timeline frame from Scene Start to Scene End into one VID. "
        "Uses the current camera view without rotating directions or animation slots."
    )
    bl_options = {"REGISTER"}

    def _start_modal(self, context):
        settings = context.scene.locoland_vid_export
        settings.render_log = ""
        if bool(getattr(settings, "export_busy", False)):
            self.report({"WARNING"}, "Another export is already running")
            return {"CANCELLED"}

        path = _require_output_path_selected(context, settings, self)
        if not path:
            return {"CANCELLED"}
        if not _preflight_or_report(context, settings, self, path, operation="animation", needs_camera=True):
            return {"CANCELLED"}
        if os.path.exists(path) and not bool(getattr(settings, "animation_overwrite_output", True)):
            self.report({"ERROR"}, "Output VID already exists and Overwrite Output is OFF")
            return {"CANCELLED"}

        scene = context.scene
        first = int(scene.frame_start)
        last = int(scene.frame_end)
        # Animation means every integer frame in the Blender scene range.
        # Do not use direction counts, animation slots, or frame skipping.
        frames = list(range(first, last + 1))
        if not frames:
            self.report({"ERROR"}, "The Blender scene has an empty frame range")
            return {"CANCELLED"}

        old_render_settings = None
        try:
            _ensure_supported_baseline_format(settings)
            # Keep the add-on's selected sprite dimensions, but do not alter the
            # active camera, camera pivot, lights, model transforms or direction.
            # Snapshot scene render settings before applying the export size.
            old_render_settings = {
                "resolution_x": int(scene.render.resolution_x),
                "resolution_y": int(scene.render.resolution_y),
                "resolution_percentage": int(scene.render.resolution_percentage),
                "film_transparent": bool(scene.render.film_transparent),
            }
            self._old_render_settings = old_render_settings
            scene.render.resolution_percentage = 100
            scene.render.resolution_x = int(settings.render_width)
            scene.render.resolution_y = int(settings.render_height)
            scene.render.film_transparent = True
        except Exception as exc:
            _log_script_exception("Animation render setup", exc, settings)
            if old_render_settings:
                try:
                    scene.render.resolution_x = old_render_settings["resolution_x"]
                    scene.render.resolution_y = old_render_settings["resolution_y"]
                    scene.render.resolution_percentage = old_render_settings["resolution_percentage"]
                    scene.render.film_transparent = old_render_settings["film_transparent"]
                except Exception:
                    pass
            self.report({"ERROR"}, f"Animation setup failed: {exc}")
            return {"CANCELLED"}

        self._scene = scene
        self._settings = settings
        self._old_direction = int(getattr(settings, "direction", 1))
        settings.direction = 1
        self._output_path = path
        self._frames = frames
        self._frame_index = 0
        self._rgba_frames = []
        self._zword_frames = [] if _locoland_should_capture_z_words(settings) else None
        self._needs_main_position = _locoland_should_capture_main_position(settings)
        self._shadow_point_frames = [] if _locoland_shadow_points_enabled(settings) else None
        self._shadow_volume_report_callback = _locoland_once_report_callback(self.report)
        # Filled after resolving the export scope below.  Resolving it here
        # would leave ``export_objects`` undefined on the first animation start.
        self._shadow_volume_objects = []
        self._width = None
        self._height = None
        self._old_frame = int(scene.frame_current)
        self._render_session = None
        self._position_session = None
        self._timer = None
        self._window_manager = context.window_manager
        self._isolation = []
        self._shadowcaster_states = []
        # Blender 5.3 TIMER events may not expose an ``event.timer`` handle.
        # Throttle accepted TIMER events by monotonic time as a cross-version
        # fallback while retaining handle filtering on versions that provide it.
        self._last_timer_tick = 0.0
        self._timer_interval = 0.05
        self._progress_started = False
        self._finished = False
        self._cancel_requested = False
        self._export_temp_dir = None
        self._frame_attempt = 0
        self._retry_pending = False
        self._retry_at = 0.0

        try:
            from .render.temp import create_export_temp_dir
            self._export_temp_dir = create_export_temp_dir(path)
            _begin_export_progress(
                context, settings, "Animation export", len(frames),
                f"Rendering Blender frames {first}–{last}",
            )
            self._progress_started = True
            _append_log(
                settings,
                f"Timeline animation started: frames={first}-{last}; step=1; "
                f"count={len(frames)}; camera and direction remain unchanged; output={os.path.basename(path)}",
            )
            export_objects = _resolve_export_objects(context, settings)
            if not export_objects:
                raise RuntimeError("No export objects found")
            self._shadow_volume_objects = list(export_objects)
            self._isolation = _begin_object_core_isolation(context, settings, export_objects)
            self._shadowcaster_states = _locoland_begin_shadowcaster_exclusion(context, settings)
            self._timer = self._window_manager.event_timer_add(0.05, window=context.window)
            self._window_manager.modal_handler_add(self)
            self._start_next_frame(context)
            return {"RUNNING_MODAL"}
        except Exception as exc:
            _log_script_exception("Animation export start", exc, settings)
            return self._finish(context, success=False, note=f"Animation start failed: {exc}")

    def invoke(self, context, event):
        return self._start_modal(context)

    def execute(self, context):
        return self._start_modal(context)

    def _schedule_frame_retry(self, context, reason: str) -> bool:
        """Schedule at most two retries for a Blender-cancelled animation frame."""
        if self._cancel_requested or self._frame_attempt >= 3:
            return False
        attempt = int(self._frame_attempt)
        position_session = getattr(self, "_position_session", None)
        if position_session is not None:
            try:
                from .render.depth_capture import cancel_position_pass_capture
                cancel_position_pass_capture(position_session)
            except Exception as cleanup_exc:
                _log_script_exception("Position session cleanup before retry", cleanup_exc, self._settings)
            self._position_session = None
        self._frame_attempt = attempt + 1
        self._retry_pending = True
        # A short increasing backoff gives Blender time to release the cancelled
        # render job, flush EXR handles and restore the depsgraph before retry.
        retry_delay = 0.35 * float(self._frame_attempt - 1)
        self._retry_at = time.monotonic() + retry_delay
        frame_number = int(self._frames[self._frame_index])
        _append_log(
            self._settings,
            f"Blender cancelled frame {frame_number} on attempt {attempt}/3; "
            f"retry {self._frame_attempt}/3 scheduled in {retry_delay:.2f}s: {reason}",
        )
        print(
            f"[Locoland VID Exporter] Blender cancelled frame {frame_number} "
            f"on attempt {attempt}/3; scheduling retry {self._frame_attempt}/3. "
            f"Reason: {reason}", flush=True,
        )
        return True

    def _start_next_frame(self, context):
        if self._cancel_requested:
            return
        if self._frame_index >= len(self._frames):
            self._write_final_vid(context)
            return

        from .render.capture import begin_render_capture_async
        frame_number = int(self._frames[self._frame_index])
        if not self._frame_attempt:
            self._frame_attempt = 1
        attempt = self._frame_attempt
        token = f"frame_{frame_number:06d}_attempt_{attempt}"

        self._scene.frame_set(frame_number)
        context.view_layer.update()
        try:
            if self._needs_main_position:
                from .render.depth_capture import begin_position_pass_capture
                self._position_session = begin_position_pass_capture(
                    context, temp_dir=self._export_temp_dir, token=token
                )
            _update_export_progress(
                context, self._settings, self._frame_index, len(self._frames),
                f"Rendering Blender frame {frame_number} ({self._frame_index + 1}/{len(self._frames)}), attempt {attempt}/3",
            )
            _append_log(self._settings, f"Animation frame render: scene_frame={frame_number}; attempt={attempt}/3")
            self._render_session = begin_render_capture_async(
                context,
                label=f"animation frame {frame_number} (attempt {attempt}/3)",
                unpremultiply=self._position_session is None,
                external_exr_dir=(
                    self._position_session.get("tmpdir")
                    if self._position_session is not None else None
                ),
                external_exr_prefix=(
                    self._position_session.get("color_prefix")
                    if self._position_session is not None else None
                ),
                temp_dir=self._export_temp_dir,
                temp_prefix=f"color_{token}",
            )
        except Exception as exc:
            if "blender cancelled render" in str(exc).lower() and self._schedule_frame_retry(context, str(exc)):
                _log_script_exception(f"Animation frame {frame_number} render start cancelled; retrying", exc, self._settings)
                self._render_session = None
                return
            raise

    def _consume_rendered_frame(self, context):
        from .render.capture import finish_render_capture_async
        session = self._render_session
        self._render_session = None
        width, height, rgba = finish_render_capture_async(context, session)
        if self._width is None:
            self._width, self._height = width, height
        elif (self._width, self._height) != (width, height):
            raise RuntimeError("Render resolution changed during animation capture")

        frame_index = self._frame_index
        main_z_words = None
        main_shadow_z_words = None
        if self._needs_main_position and self._position_session is None:
            raise RuntimeError("Position pass session is missing for this animation frame")
        if self._position_session is not None:
            from .render.depth_capture import (
                cancel_position_pass_capture,
                finish_position_pass_capture,
            )
            if _locoland_has_visible_alpha(rgba, self._settings):
                z_result = finish_position_pass_capture(context, self._position_session, rgba)
                self._position_session = None
                main_z_words = z_result.z_words
                main_shadow_z_words = z_result.shadow_z_words
                for warning in z_result.warnings:
                    _append_log(self._settings, warning)
                    self.report({"WARNING"}, _compact_status_message(warning))
                if self._zword_frames is not None:
                    if main_z_words is None:
                        raise RuntimeError("Object with Z did not produce Position depth data for this animation frame")
                    self._zword_frames.append(main_z_words)
            else:
                cancel_position_pass_capture(self._position_session)
                self._position_session = None
                if self._zword_frames is not None:
                    self._zword_frames.append(bytes(width * height * 2))

        if self._shadow_point_frames is not None:
            self._shadow_point_frames.append(_locoland_capture_shadow_points(
                context, self._settings, rgba, main_shadow_z_words, width, height,
                temp_dir=self._export_temp_dir,
                token=f"frame_{int(self._frames[frame_index]):06d}",
                export_objects=getattr(self, "_shadow_volume_objects", None),
                report_callback=getattr(self, "_shadow_volume_report_callback", self.report),
            ))

        self._rgba_frames.append(rgba)
        self._frame_index += 1
        self._frame_attempt = 0
        _update_export_progress(
            context, self._settings, self._frame_index, len(self._frames),
            f"Rendered {self._frame_index}/{len(self._frames)} Blender frames",
        )
        try:
            self._window_manager.progress_update(self._frame_index)
        except Exception:
            pass
        _append_log(
            self._settings,
            f"Animation frame captured: scene_frame={self._frames[frame_index]}; "
            f"image={width}x{height}; output_frame={frame_index}",
        )

    def _write_final_vid(self, context):
        from .vid.writer import write_locoland_vid
        if self._cancel_requested:
            return
        if not self._rgba_frames:
            raise RuntimeError("Animation export produced no rendered frames")
        if len(self._rgba_frames) != len(self._frames):
            raise RuntimeError(
                f"Animation capture count mismatch: expected {len(self._frames)}, "
                f"captured {len(self._rgba_frames)}"
            )
        _update_export_progress(
            context, self._settings, len(self._frames), len(self._frames),
            "Writing animation VID",
        )
        _append_log(
            self._settings,
            f"Writing timeline animation VID: frames={len(self._rgba_frames)}; "
            f"size={self._width}x{self._height}; output={os.path.basename(self._output_path)}",
        )
        result = write_locoland_vid(
            self._output_path,
            self._settings,
            self._rgba_frames,
            self._width,
            self._height,
            zword_frames=self._zword_frames,
            shadow_point_frames=self._shadow_point_frames,
            temp_dir=self._export_temp_dir,
        )
        _verify_vid_output_written(self._settings, result)
        if result.frame_count != len(self._frames):
            raise RuntimeError(
                f"Animation VID frame count mismatch: expected {len(self._frames)}, "
                f"wrote {result.frame_count}"
            )
        _append_log(
            self._settings,
            f"Animation VID written: frames={result.frame_count}; "
            f"source_range={self._frames[0]}-{self._frames[-1]}; "
            f"size={self._width}x{self._height}",
        )
        self._finish(
            context,
            success=True,
            note=f"Animation finished: {result.frame_count} frames",
            report_message=f"Animation VID written: {result.frame_count} frames",
        )

    def _finish(self, context, *, success: bool, note: str, report_message: str = ""):
        if getattr(self, "_finished", False):
            return {"FINISHED" if success else "CANCELLED"}
        self._finished = True
        try:
            session = getattr(self, "_render_session", None)
            if session is not None:
                state = session.get("state", {})
                if not state.get("done"):
                    # Do not delete the EXR directory while Blender is still
                    # rendering into it. Let Blender finish/cancel the render
                    # before releasing its output path and handlers.
                    self._cancel_requested = True
                    state["cancel_requested"] = True
                    self._finished = False
                    return {"RUNNING_MODAL"}
                from .render.capture import cancel_render_capture_async
                cancel_render_capture_async(context, session)
                self._render_session = None
        except Exception as cleanup_exc:
            _log_script_exception("Animation render-session cleanup", cleanup_exc, getattr(self, "_settings", None))
        try:
            position_session = getattr(self, "_position_session", None)
            if position_session is not None:
                from .render.depth_capture import cancel_position_pass_capture
                cancel_position_pass_capture(position_session)
                self._position_session = None
        except Exception as cleanup_exc:
            _log_script_exception("Animation Position-session cleanup", cleanup_exc, getattr(self, "_settings", None))
        try:
            _locoland_restore_shadowcaster_exclusion(context, getattr(self, "_shadowcaster_states", []))
            self._shadowcaster_states = []
        except Exception as cleanup_exc:
            _log_script_exception("Animation shadowcaster exclusion cleanup", cleanup_exc, getattr(self, "_settings", None))
        try:
            _restore_object_core_isolation(context, getattr(self, "_isolation", []))
            self._isolation = []
        except Exception as cleanup_exc:
            _log_script_exception("Animation render isolation cleanup", cleanup_exc, getattr(self, "_settings", None))
        try:
            scene = getattr(self, "_scene", None)
            old_render = getattr(self, "_old_render_settings", None)
            if scene is not None and old_render:
                scene.render.resolution_x = old_render["resolution_x"]
                scene.render.resolution_y = old_render["resolution_y"]
                scene.render.resolution_percentage = old_render["resolution_percentage"]
                scene.render.film_transparent = old_render["film_transparent"]
            if scene is not None:
                scene.frame_set(int(self._old_frame))
                context.view_layer.update()
        except Exception as cleanup_exc:
            _log_script_exception("Animation scene-state restoration", cleanup_exc, getattr(self, "_settings", None))
        try:
            if hasattr(self, "_old_direction"):
                self._settings.direction = int(self._old_direction)
        except Exception as cleanup_exc:
            _log_script_exception("Animation direction restoration", cleanup_exc, getattr(self, "_settings", None))
        try:
            temp_dir = getattr(self, "_export_temp_dir", None)
            if temp_dir:
                from .render.temp import safe_cleanup_export_temp_dir
                safe_cleanup_export_temp_dir(temp_dir, operation="Animation temporary directory cleanup")
                self._export_temp_dir = None
        except Exception as cleanup_exc:
            _log_script_exception("Animation temporary directory cleanup", cleanup_exc, self._settings)
        try:
            timer = getattr(self, "_timer", None)
            if timer is not None:
                self._window_manager.event_timer_remove(timer)
                self._timer = None
        except Exception as cleanup_exc:
            _log_script_exception("Animation timer cleanup", cleanup_exc, getattr(self, "_settings", None))
        if getattr(self, "_progress_started", False):
            _end_export_progress(context, self._settings, success=success, note=note)
            self._progress_started = False
        if report_message:
            self.report({"INFO"}, report_message)
        elif not success:
            self.report({"WARNING" if self._cancel_requested else "ERROR"}, note)
        return {"FINISHED" if success else "CANCELLED"}

    def modal(self, context, event):
        if event.type == "ESC" and event.value == "PRESS":
            self._cancel_requested = True
            _append_log(self._settings, "Animation export cancellation requested by Escape")
            session = getattr(self, "_render_session", None)
            if session is not None and not session.get("state", {}).get("done", False):
                # Let Blender's own modal render operator receive Escape and
                # cancel its render job. We clean the EXR/session after its
                # render_cancel/render_complete handler reports completion.
                session.setdefault("state", {})["cancel_requested"] = True
                return {"PASS_THROUGH"}
            return self._finish(context, success=False, note="Animation export cancelled by user")

        if event.type != "TIMER":
            return {"PASS_THROUGH"}

        # ``Event.timer`` is not present on all supported Blender builds
        # (including some Blender 5.3 event paths). Use it when available,
        # otherwise accept TIMER events and throttle them to our timer cadence.
        event_timer = getattr(event, "timer", None)
        if event_timer is not None and event_timer != self._timer:
            return {"PASS_THROUGH"}
        now = time.monotonic()
        if now - getattr(self, "_last_timer_tick", 0.0) < getattr(self, "_timer_interval", 0.05) * 0.8:
            return {"PASS_THROUGH"}
        self._last_timer_tick = now

        if self._cancel_requested:
            session = getattr(self, "_render_session", None)
            if session is not None and not session.get("state", {}).get("done", False):
                return {"RUNNING_MODAL"}
            return self._finish(context, success=False, note="Animation export cancelled by user")

        try:
            if self._retry_pending:
                if now < self._retry_at:
                    return {"RUNNING_MODAL"}
                self._retry_pending = False
                self._start_next_frame(context)
                return {"RUNNING_MODAL"}

            if self._render_session is not None:
                from .render.capture import async_render_capture_done
                if not async_render_capture_done(self._render_session):
                    return {"RUNNING_MODAL"}
                state = self._render_session.get("state", {})
                if state.get("cancelled"):
                    from .render.capture import cancel_render_capture_async
                    cancel_render_capture_async(context, self._render_session)
                    self._render_session = None
                    if self._schedule_frame_retry(context, "render_cancel handler reported cancellation"):
                        return {"RUNNING_MODAL"}
                    frame_number = int(self._frames[self._frame_index])
                    raise RuntimeError(
                        f"Blender cancelled animation frame {frame_number} after 3 attempts; export stopped"
                    )
                self._consume_rendered_frame(context)

            if self._frame_index < len(self._frames):
                self._start_next_frame(context)
                return {"RUNNING_MODAL"}

            self._write_final_vid(context)
            return {"FINISHED"}
        except Exception as exc:
            _log_script_exception("Animation export", exc, self._settings)
            _append_log(self._settings, f"Animation export failed: {exc}")
            return self._finish(context, success=False, note=f"Animation export failed: {exc}")


class LocolandVID_OT_shadow_preview:
    bl_idname = "locoland.shadow_preview"
    bl_label = "Build Shadow Preview"
    bl_description = "Run the selected shadow-point pipeline and preview its final VID ground projection"
    bl_options = {"REGISTER", "UNDO"}

    action = "BUILD"

    @classmethod
    def poll(cls, context):
        scene = getattr(context, "scene", None)
        settings = getattr(scene, "locoland_vid_export", None) if scene else None
        return bool(
            scene is not None
            and settings is not None
            and _locoland_shadow_mode(settings) != "NONE"
            and not bool(getattr(settings, "export_busy", False))
        )

    def execute(self, context):
        import shutil
        import tempfile

        scene = context.scene
        settings = scene.locoland_vid_export
        from .render.silhouette_preview import (
            create_shadow_preview,
            has_shadow_preview,
            remove_shadow_preview,
            vid_shadow_points_to_world_loop,
        )

        if self.action == "REMOVE":
            removed = remove_shadow_preview(scene)
            self.report({"INFO"}, "Shadow preview removed" if removed else "No shadow preview to remove")
            return {"FINISHED"}

        mode = _locoland_shadow_mode(settings)
        if mode == "NONE":
            self.report({"WARNING"}, "Select a shadow mode before building a preview")
            return {"CANCELLED"}

        temp_dir = tempfile.mkdtemp(prefix="locoland_vid_shadow_preview_")
        camera_state = None
        isolation_states = []
        shadowcaster_states = []
        position_session = None
        try:
            camera_state = _capture_preview_camera_state(context)
            # Preview uses the active camera exactly as positioned by the user.
            # Applying export calibration here would move the rig before the pass
            # and distort the first preview when saved settings are not synchronized.
            _ensure_supported_baseline_format(settings)
            from .scene_setup import apply_locoland_render_setup
            apply_locoland_render_setup(context)
            try:
                context.view_layer.update()
            except Exception:
                pass

            export_objects = _resolve_export_objects(context, settings)
            if not export_objects and getattr(settings, "shadowcaster_object", None) is not None:
                export_objects = [settings.shadowcaster_object]
            if not export_objects:
                raise RuntimeError("No export objects are available for the shadow preview")
            isolation_states = _begin_object_core_isolation(context, settings, export_objects)
            shadowcaster_states = _locoland_begin_shadowcaster_exclusion(context, settings)

            from .render.capture import _expected_render_size
            width, height = _expected_render_size(scene)
            report_once = _locoland_once_report_callback(self.report)
            token = f"preview_frame_{int(scene.frame_current)}"

            if mode == "ALPHA_BASED" and getattr(settings, "shadowcaster_object", None) is None:
                # Same combined color + Position/Depth render as normal export.
                from .render.depth_capture import (
                    begin_position_pass_capture,
                    cancel_position_pass_capture,
                    finish_position_pass_capture,
                )
                alpha_threshold = _locoland_alpha_threshold(settings)
                position_session = begin_position_pass_capture(
                    context,
                    temp_dir=temp_dir,
                    token=token,
                    alpha_threshold=alpha_threshold,
                )
                try:
                    width, height, rgba, edge_report = _render_current_rgba(
                        context,
                        frame_index=0,
                        do_render=True,
                        unpremultiply=False,
                        external_exr_dir=position_session.get("tmpdir"),
                        external_exr_prefix=position_session.get("color_prefix"),
                        temp_dir=temp_dir,
                        temp_prefix=f"preview_color_{token}",
                        alpha_threshold=alpha_threshold,
                    )
                    if not _locoland_has_visible_alpha(rgba, settings):
                        cancel_position_pass_capture(position_session)
                        position_session = None
                        points = []
                    else:
                        z_result = finish_position_pass_capture(context, position_session, rgba)
                        position_session = None
                        for warning in z_result.warnings:
                            _append_log(settings, warning)
                            report_once({"WARNING"}, _compact_status_message(warning))
                        points = _locoland_capture_shadow_points(
                            context, settings, rgba, z_result.shadow_z_words,
                            width, height, temp_dir=temp_dir, token=token,
                            export_objects=export_objects,
                            report_callback=report_once,
                        )
                finally:
                    if position_session is not None:
                        cancel_position_pass_capture(position_session)
                        position_session = None
            else:
                # Shadow Volume extracts evaluated geometry. Silhouette performs
                # its shadow-mask render plus full ray-resolution pass. Alpha-Based
                # with a Shadowcaster performs its isolated color/Position/Depth pass.
                points = _locoland_capture_shadow_points(
                    context,
                    settings,
                    None,
                    None,
                    width,
                    height,
                    temp_dir=temp_dir,
                    token=token,
                    export_objects=export_objects,
                    report_callback=report_once,
                )

            if not points:
                raise RuntimeError(
                    f"{mode.replace('_', ' ').title()} produced no valid shadow points for the current frame"
                )

            world_loop, line_radius = vid_shadow_points_to_world_loop(
                context, points, width, height
            )
            create_shadow_preview(
                context,
                [world_loop],
                line_radius,
                mode=mode,
            )
            if not has_shadow_preview(scene):
                raise RuntimeError("The final VID shadow points could not be displayed as a preview")

            _append_log(
                settings,
                f"Shadow preview built from final {mode} output: frame={scene.frame_current}; "
                f"points={len(points)}; world_curve_vertices={len(world_loop)}",
            )
            self.report(
                {"INFO"},
                f"{mode.replace('_', ' ').title()} shadow preview built ({len(points)} points)",
            )
            return {"FINISHED"}
        except Exception as exc:
            _log_script_exception("Build VID shadow preview", exc, settings)
            _append_log(settings, f"Shadow preview failed ({mode}): {exc}")
            self.report({"ERROR"}, f"Shadow preview failed: {exc}")
            return {"CANCELLED"}
        finally:
            if position_session is not None:
                try:
                    from .render.depth_capture import cancel_position_pass_capture
                    cancel_position_pass_capture(position_session)
                except Exception as cleanup_exc:
                    _log_script_exception("Shadow preview Position-session cleanup", cleanup_exc, settings)
            try:
                _restore_object_core_isolation(context, isolation_states)
            except Exception as cleanup_exc:
                _log_script_exception("Shadow preview object-isolation cleanup", cleanup_exc, settings)
            try:
                _locoland_restore_shadowcaster_exclusion(context, shadowcaster_states)
            except Exception as cleanup_exc:
                _log_script_exception("Shadow preview Shadowcaster cleanup", cleanup_exc, settings)
            try:
                _restore_preview_camera_state(context, camera_state)
            except Exception as cleanup_exc:
                _log_script_exception("Shadow preview camera-state restoration", cleanup_exc, settings)
            try:
                shutil.rmtree(temp_dir, ignore_errors=True)
            except Exception:
                pass


def make_classes():
    """Create and return the Blender operator classes used by the add-on."""
    import bpy
    from bpy.props import EnumProperty, IntProperty, StringProperty

    class _SetupScene(LocolandVID_OT_setup_scene, bpy.types.Operator):
        pass

    class _ResetLight(LocolandVID_OT_reset_light, bpy.types.Operator):
        pass

    class _ResetCamera(LocolandVID_OT_reset_camera, bpy.types.Operator):
        pass

    class _ApplyExportPreset(LocolandVID_OT_apply_export_preset, bpy.types.Operator):
        pass

    class _CenterObjectToScene(LocolandVID_OT_center_object_to_scene, bpy.types.Operator):
        pass

    class _LoadCameraBackground(LocolandVID_OT_load_camera_background, bpy.types.Operator):
        filepath: StringProperty(name="Image File", subtype="FILE_PATH")
        filter_glob: StringProperty(
            default="*.png;*.jpg;*.jpeg;*.bmp;*.tif;*.tiff;*.tga;*.exr;*.hdr",
            options={"HIDDEN"},
        )

    class _ExportCurrentFrame(LocolandVID_OT_export_current_frame, bpy.types.Operator):
        pass

    class _RenderDirections(LocolandVID_OT_render_directions, bpy.types.Operator):
        direction_count: IntProperty(name="Direction Count", default=8, min=1, max=32)

    class _RenderAnimation(LocolandVID_OT_render_animation, bpy.types.Operator):
        pass

    class _ShadowPreview(LocolandVID_OT_shadow_preview, bpy.types.Operator):
        action: EnumProperty(
            name="Action",
            items=(
                ("BUILD", "Build", "Build preview for the current frame"),
                ("UPDATE", "Update", "Rebuild preview for the current frame"),
                ("REMOVE", "Remove", "Remove the current preview"),
            ),
            default="BUILD",
            options={"HIDDEN"},
        )

    return [
        _SetupScene,
        _ResetLight,
        _ResetCamera,
        _ApplyExportPreset,
        _CenterObjectToScene,
        _LoadCameraBackground,
        _ExportCurrentFrame,
        _RenderDirections,
        _RenderAnimation,
        _ShadowPreview,
    ]
