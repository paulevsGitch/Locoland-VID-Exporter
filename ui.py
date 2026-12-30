# SPDX-License-Identifier: MIT
"""Compact single-panel Blender UI for the Locoland VID exporter."""
from __future__ import annotations


def _short(text: str, limit: int = 92) -> str:
    """Return a single-line progress note suitable for the narrow sidebar."""
    value = " ".join(str(text or "").replace("\t", " ").split())
    return value if len(value) <= limit else value[: max(0, limit - 1)] + "…"


def _draw_output_warning(layout, settings) -> None:
    """Show a concise warning until an explicit output file is selected."""
    raw = str(getattr(settings, "output_path", "") or "").strip().replace("\\", "/")
    if raw in {"", "render_temp.vid", "//render_temp.vid"}:
        layout.label(text="Select an output VID file before exporting.", icon="ERROR")


class LocolandVID_PT_exporter:
    """Single panel containing scene setup and all exporter controls."""

    bl_label = "Locoland VID Exporter"
    bl_idname = "LocolandVID_PT_exporter"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Locoland VID"

    def draw(self, context):
        layout = self.layout
        settings = context.scene.locoland_vid_export
        layout.use_property_split = False
        layout.use_property_decorate = False

        try:
            from .scene_setup import scene_has_locoland_rig
            rig_ready = scene_has_locoland_rig(context.scene)
        except Exception:
            rig_ready = False
        busy = bool(getattr(settings, "export_busy", False))

        root = layout.column(align=True)
        setup_row = root.row(align=True)
        setup_row.enabled = not rig_ready and not busy
        setup_row.scale_y = 1.15
        setup_row.operator("locoland.setup_scene", text="Setup Scene", icon="SCENE_DATA")
        if not rig_ready:
            root.label(text="Set up the scene to enable export controls.", icon="INFO")

        # All controls below Setup Scene are intentionally inactive until the
        # dedicated rig collection is linked into this scene.
        controls = root.column(align=True)
        controls.enabled = rig_ready and not busy

        commands = controls.column(align=True)
        commands.label(text="Render", icon="RENDER_STILL")
        commands.row(align=True).operator(
            "locoland.export_current_frame", text="Current Frame", icon="RENDER_STILL"
        )
        row = commands.row(align=True)
        for count in (8, 16, 32):
            op = row.operator("locoland.render_directions", text=f"{count} Directions")
            op.direction_count = count
        commands.row(align=True).operator(
            "locoland.render_animation", text="Animation", icon="RENDER_ANIMATION"
        )
        controls.prop(settings, "frame_speed", text="Frame Speed (ms)")
        controls.prop(settings, "hide_render_window", text="Hide Render Window")

        progress_row = controls.row(align=True)
        progress_row.label(text="Progress", icon="TIME")
        pct = max(0, min(100, int(getattr(settings, "export_progress_percent", 0) or 0)))
        meter = progress_row.row(align=True)
        meter.enabled = False
        meter.prop(settings, "export_progress_percent", text=f"{pct}%", slider=True)
        if busy:
            label = str(getattr(settings, "export_progress_label", "Rendering") or "Rendering")
            current = int(getattr(settings, "export_progress_current", 0) or 0)
            total = int(getattr(settings, "export_progress_total", 0) or 0)
            controls.label(text=f"{label}: {current}/{total}" if total else label)
            note = str(getattr(settings, "export_progress_note", "") or "")
            if note:
                controls.label(text=_short(note), icon="INFO")

        controls.separator(factor=1.0)
        row = controls.row(align=True)
        row.label(text="Output", icon="FILE_FOLDER")
        row.prop(settings, "output_path", text="")
        _draw_output_warning(controls, settings)

        row = controls.row(align=True)
        row.label(text="Preset", icon="PRESET")
        row.prop(settings, "export_mode", text="")
        row.operator("locoland.apply_export_preset", text="Apply", icon="CHECKMARK")

        controls.separator(factor=1.0)
        row = controls.row(align=True)
        row.label(text="Image Size", icon="IMAGE_DATA")
        row.prop(settings, "render_size_preset", text="")
        row = controls.row(align=True)
        row.prop(settings, "render_width", text="Width")
        row.prop(settings, "render_height", text="Height")

        controls.separator(factor=1.1)
        row = controls.row(align=True)
        row.label(text="Camera", icon="CAMERA_DATA")
        row.operator("locoland.reset_camera", text="Reset", icon="LOOP_BACK")
        row.operator("locoland.center_object_to_scene", text="Center", icon="EMPTY_AXIS")
        row = controls.row(align=True)
        row.prop(settings, "camera_height", text="Height")
        row.prop(settings, "camera_distance", text="Distance")
        row = controls.row(align=True)
        row.prop(settings, "camera_target_z", text="Target Z")
        row.prop(settings, "camera_ortho_scale", text="Zoom")
        row = controls.row(align=True)
        row.prop(settings, "camera_yaw_offset_deg", text="Yaw")
        row = controls.row(align=True)
        row.prop(settings, "camera_background_image", text="Background Image")
        row.operator("locoland.load_camera_background", text="", icon="FILE_FOLDER")

        controls.separator(factor=1.1)
        light_header = controls.row(align=True)
        light_header.label(text="Sun Light", icon="LIGHT_SUN")
        light_header.operator("locoland.reset_light", text="Reset", icon="LOOP_BACK")

        heading = controls.row(align=True)
        heading.label(text="Position")
        heading.label(text="Aiming At")
        for axis, axis_name in enumerate(("X", "Y", "Z")):
            row = controls.row(align=True)
            row.prop(settings, "lighting_direct_location", index=axis, text=axis_name)
            row.prop(settings, "lighting_direct_target", index=axis, text=axis_name)

        row = controls.row(align=True)
        row.prop(settings, "lighting_direct_energy", text="Strength")
        row.prop(settings, "lighting_direct_angle", text="Angle")
        controls.prop(settings, "lighting_direct_shadow", text="Sun Shadows")

        controls.separator(factor=1.1)
        shadow_box = controls.box()
        shadow_column = shadow_box.column(align=True)
        shadow_column.label(text="VID Shadow Points", icon="MODIFIER")
        shadow_column.prop(settings, "shadow_mode", text="Mode")
        mode = str(getattr(settings, "shadow_mode", "NONE"))
        if mode in {"ALPHA_BASED", "SHADOW_VOLUME", "SILHOUETTE"}:
            shadow_column.prop(settings, "shadowcaster_object", text="Shadowcaster")
            if mode == "ALPHA_BASED":
                shadow_column.label(
                    text="Rendered separately using Alpha / Position / Depth",
                    icon="RENDER_STILL",
                )
            elif mode == "SHADOW_VOLUME":
                shadow_column.label(
                    text="Uses evaluated geometry and instances; simplified Shadowcaster recommended",
                    icon="MESH_DATA",
                )
            elif mode == "SILHOUETTE":
                shadow_column.label(
                    text="Renders the cast shadow and resolves final 3D VID points",
                    icon="SHADING_RENDERED",
                )
            if mode != "NONE":
                from .render.silhouette_preview import has_shadow_preview
                preview_exists = has_shadow_preview(context.scene)
                preview_row = shadow_column.row(align=True)
                preview_op = preview_row.operator(
                    "locoland.shadow_preview",
                    text="Remove Shadow Preview" if preview_exists else "Build Shadow Preview",
                    icon="X" if preview_exists else "CURVE_DATA",
                )
                preview_op.action = "REMOVE" if preview_exists else "BUILD"
                if preview_exists:
                    update_op = preview_row.operator(
                        "locoland.shadow_preview",
                        text="Update Shadow Preview",
                        icon="FILE_REFRESH",
                    )
                    update_op.action = "UPDATE"
                    preview_obj = next(
                        (obj for obj in context.scene.objects
                         if bool(obj.get("locoland_vid_shadow_preview", False))),
                        None,
                    )
                    if preview_obj is not None:
                        preview_frame = int(preview_obj.get("locoland_vid_shadow_preview_frame", -1))
                        preview_mode = str(preview_obj.get("locoland_vid_shadow_preview_mode", ""))
                        shadow_column.label(
                            text=f"Preview: {preview_mode.replace('_', ' ').title()} / frame {preview_frame}",
                            icon="INFO",
                        )


def make_classes():
    """Return the one Blender panel class registered by this module."""
    import bpy

    class _Panel(LocolandVID_PT_exporter, bpy.types.Panel):
        pass

    return [_Panel]
