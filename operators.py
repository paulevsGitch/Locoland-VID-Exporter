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
            _append_log(settings, "Sun reset to Locoland defaults: Strength 5, white, direction (-0.49, -0.35, 0.80), Angle 2.5°")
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


def _alpha_edge_report(width: int, height: int, rgba, frame_index: int = 0) -> dict:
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
            if a:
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
    edge = _alpha_edge_report(width, height, rgba, frame_index)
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
        isolation = []
        progress_started = False
        success = False
        position_session = None
        export_temp_dir = None
        try:
            from .render.temp import create_export_temp_dir
            export_temp_dir = create_export_temp_dir(path)
            _ensure_supported_baseline_format(settings)
            _begin_export_progress(context, settings, "Single frame export", 4, "Preparing scene")
            progress_started = True
            _append_log(settings, f"Export current frame started: {path}; writer_mode={getattr(settings, 'writer_mode', 'SAFE_SPRITE_BASELINE')}")
            _apply_locoland_camera_calibration(context, settings, 1)
            from .scene_setup import apply_locoland_render_setup
            apply_locoland_render_setup(context)
            objs = _resolve_export_objects(context, settings)
            if not objs:
                raise RuntimeError("No export objects found")
            isolation = _begin_object_core_isolation(context, settings, objs)
            _append_log(settings, "Camera framing: selected camera prepared; no per-frame recenter")
            _append_log(settings, f"Rendering current frame, size={context.scene.render.resolution_x}x{context.scene.render.resolution_y}, camera={context.scene.camera.name if context.scene.camera else 'None'}")
            needs_z = _locoland_should_capture_z_words(settings)
            if needs_z:
                from .render.depth_capture import begin_position_pass_capture
                position_session = begin_position_pass_capture(
                    context, temp_dir=export_temp_dir, token="current_frame"
                )
            _update_export_progress(context, settings, 1, 4, "Rendering color and Position passes")
            # Object with Z needs a fresh render so its Position data is emitted
            # alongside color, even when Render before export is disabled.
            width, height, rgba, edge_report = _render_current_rgba(
                context, frame_index=0,
                do_render=(bool(settings.render_before_export) or needs_z),
                unpremultiply=not needs_z,
                external_exr_dir=(position_session.get("tmpdir") if needs_z else None),
                external_exr_prefix=(position_session.get("color_prefix") if needs_z else None),
                temp_dir=export_temp_dir,
                temp_prefix="color_current_frame",
            )
            _update_export_progress(context, settings, 2, 4, "Capturing payload")
            _append_log(settings, f"Render captured: {width}x{height}, bytes={len(rgba)}, attempt={edge_report.get('attempt', 1)}/{edge_report.get('guard_attempts', 1)}, auto_expand_removed=1 expanded={edge_report.get('expanded_count', 0)}")
            _warn_capture_edges(settings, edge_report, self.report)
            z_frames = None
            if needs_z:
                from .render.depth_capture import finish_position_pass_capture
                zres = finish_position_pass_capture(context, position_session, rgba)
                position_session = None
                for warning in zres.warnings:
                    _append_log(settings, warning)
                    self.report({"WARNING"}, _compact_status_message(warning))
                _append_log(settings, f"Inline VID-Z captured from Position: min={zres.min_z_word}, max={zres.max_z_word}")
                z_frames = [zres.z_words]
            _update_export_progress(context, settings, 3, 4, "Writing VID")
            result = write_locoland_vid(
                path, settings, [rgba], width, height,
                zword_frames=z_frames, temp_dir=export_temp_dir,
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
                _restore_object_core_isolation(context, isolation)
            except Exception as cleanup_exc:
                _log_script_exception("Current-frame render isolation restoration", cleanup_exc, settings)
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
            frames = []
            z_frames = []
            width = height = None
            wm.progress_begin(0, count)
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
                try:
                    if needs_z:
                        from .render.depth_capture import begin_position_pass_capture
                        direction_position_session = begin_position_pass_capture(
                            context, temp_dir=export_temp_dir, token=f"direction_{i + 1:03d}"
                        )
                    w, h, rgba, edge_report = _render_current_rgba(
                        context,
                        frame_index=i,
                        do_render=True,
                        unpremultiply=not needs_z,
                        external_exr_dir=(
                            direction_position_session.get("tmpdir") if needs_z else None
                        ),
                        external_exr_prefix=(
                            direction_position_session.get("color_prefix") if needs_z else None
                        ),
                        temp_dir=export_temp_dir,
                        temp_prefix=f"color_direction_{i + 1:03d}",
                    )
                    _append_log(settings, f"Captured direction {i + 1}/{count}: {w}x{h}, bytes={len(rgba)}, attempt={edge_report.get('attempt', 1)}/{edge_report.get('guard_attempts', 1)}, auto_expand_removed=1 expanded={edge_report.get('expanded_count', 0)}")
                    _warn_capture_edges(settings, edge_report, self.report)
                    if width is None:
                        width, height = w, h
                    elif width != w or height != h:
                        raise RuntimeError("Render resolution changed during direction sequence")
                    frames.append(rgba)
                    if needs_z:
                        from .render.depth_capture import finish_position_pass_capture
                        zres = finish_position_pass_capture(context, direction_position_session, rgba)
                        direction_position_session = None
                        for warning in zres.warnings:
                            _append_log(settings, warning)
                            self.report({"WARNING"}, _compact_status_message(warning))
                        z_frames.append(zres.z_words)
                        _append_log(settings, f"Captured Position Z direction {i + 1}/{count}: min={zres.min_z_word}, max={zres.max_z_word}")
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
                zword_frames=(z_frames if z_frames else None), temp_dir=export_temp_dir,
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
        self._width = None
        self._height = None
        self._old_frame = int(scene.frame_current)
        self._render_session = None
        self._position_session = None
        self._timer = None
        self._window_manager = context.window_manager
        self._isolation = []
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
            self._isolation = _begin_object_core_isolation(context, settings, export_objects)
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
            if self._zword_frames is not None:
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
        if self._zword_frames is not None:
            # Position was emitted by the same Cycles render as the color frame.
            from .render.depth_capture import finish_position_pass_capture
            if self._position_session is None:
                raise RuntimeError("Position pass session is missing for this animation frame")
            z_result = finish_position_pass_capture(context, self._position_session, rgba)
            self._position_session = None
            for warning in z_result.warnings:
                _append_log(self._settings, warning)
                self.report({"WARNING"}, _compact_status_message(warning))
            if z_result.z_words is None:
                raise RuntimeError("Object with Z did not produce Position depth data for the current animation frame")
            self._zword_frames.append(z_result.z_words)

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
    ]
