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


class AS1VID_PT_exporter:
    """Single panel containing all exporter controls."""

    bl_label = "Locoland VID Exporter"
    bl_idname = "AS1VID_PT_exporter"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Locoland VID"

    def draw(self, context):
        layout = self.layout
        settings = context.scene.as1_vid_export
        layout.use_property_split = False
        layout.use_property_decorate = False

        root = layout.column(align=True)
        commands = root.column(align=True)
        commands.enabled = not bool(getattr(settings, "export_busy", False))
        commands.label(text="Render", icon="RENDER_STILL")
        commands.row(align=True).operator(
            "as1vid.export_current_frame", text="Current Frame", icon="RENDER_STILL"
        )
        row = commands.row(align=True)
        for count in (8, 16, 32):
            op = row.operator("as1vid.render_directions", text=f"{count} Directions")
            op.direction_count = count
        commands.row(align=True).operator(
            "as1vid.render_animation", text="Animation", icon="RENDER_ANIMATION"
        )
        root.prop(settings, "frame_speed", text="Frame Speed (ms)")

        progress_row = root.row(align=True)
        progress_row.label(text="Progress", icon="TIME")
        pct = max(0, min(100, int(getattr(settings, "export_progress_percent", 0) or 0)))
        meter = progress_row.row(align=True)
        meter.enabled = False
        meter.prop(settings, "export_progress_percent", text=f"{pct}%", slider=True)
        if bool(getattr(settings, "export_busy", False)):
            label = str(getattr(settings, "export_progress_label", "Rendering") or "Rendering")
            current = int(getattr(settings, "export_progress_current", 0) or 0)
            total = int(getattr(settings, "export_progress_total", 0) or 0)
            root.label(text=f"{label}: {current}/{total}" if total else label)
            note = str(getattr(settings, "export_progress_note", "") or "")
            if note:
                root.label(text=_short(note), icon="INFO")

        # A little breathing room between categories without adding extra panels.
        root.separator(factor=0.9)
        row = root.row(align=True)
        row.label(text="Output", icon="FILE_FOLDER")
        row.prop(settings, "output_path", text="")
        _draw_output_warning(root, settings)

        row = root.row(align=True)
        row.label(text="Preset", icon="PRESET")
        row.prop(settings, "export_mode", text="")
        row.operator("as1vid.apply_export_preset", text="Apply", icon="CHECKMARK")

        root.separator(factor=0.8)
        row = root.row(align=True)
        row.label(text="Image Size", icon="IMAGE_DATA")
        row.prop(settings, "render_size_preset", text="")
        row = root.row(align=True)
        row.prop(settings, "render_width", text="Width")
        row.prop(settings, "render_height", text="Height")

        root.separator(factor=0.9)
        row = root.row(align=True)
        row.label(text="Camera", icon="CAMERA_DATA")
        row.operator("as1vid.apply_camera", text="Apply", icon="CHECKMARK")
        row.operator("as1vid.center_object_to_scene", text="Center Model", icon="EMPTY_AXIS")
        row = root.row(align=True)
        row.prop(settings, "camera_height", text="Height")
        row.prop(settings, "camera_distance", text="Distance")
        row = root.row(align=True)
        row.prop(settings, "camera_target_z", text="Target Z")
        row.prop(settings, "camera_ortho_scale", text="Zoom")
        row = root.row(align=True)
        row.prop(settings, "camera_yaw_offset_deg", text="Yaw")
        row = root.row(align=True)
        row.prop(settings, "camera_background_image", text="Background Image")
        row.operator("as1vid.load_camera_background", text="", icon="FILE_FOLDER")

        root.separator(factor=1.0)
        light_header = root.row(align=True)
        light_header.label(text="Sun Light", icon="LIGHT_SUN")
        light_header.operator("as1vid.update_light", text="Update Light", icon="FILE_REFRESH")

        # Two aligned columns, with one coordinate per row.
        heading = root.row(align=True)
        heading.label(text="Position")
        heading.label(text="Aiming At")
        for axis, axis_name in enumerate(("X", "Y", "Z")):
            row = root.row(align=True)
            row.prop(settings, "lighting_direct_location", index=axis, text=f"{axis_name}")
            row.prop(settings, "lighting_direct_target", index=axis, text=f"{axis_name}")

        row = root.row(align=True)
        row.prop(settings, "lighting_direct_energy", text="Light Intensity")
        row.prop(settings, "lighting_direct_angle", text="Angle")
        root.prop(settings, "lighting_direct_shadow", text="Shadows")


def make_classes():
    """Return the one Blender panel class registered by this module."""
    import bpy

    class _Panel(AS1VID_PT_exporter, bpy.types.Panel):
        pass

    return [_Panel]
