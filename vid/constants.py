# SPDX-License-Identifier: MIT
"""Per-preset alpha thresholds shared by color and data-pass capture."""

OBJECT_WITH_Z_ALPHA_THRESHOLD_BYTE = 127
TRANSPARENT_ALPHA_THRESHOLD_BYTE = 0

# Legacy fallback for direct callers that do not provide an export profile.
# Internal export paths always resolve the threshold from the selected preset.
VID_ALPHA_THRESHOLD_BYTE = 8
VID_ALPHA_THRESHOLD_PASS = (VID_ALPHA_THRESHOLD_BYTE + 0.5) / 255.0


def alpha_threshold_for_export_mode(export_mode: str | None) -> int:
    """Return the byte-alpha cutoff for the selected VID preset.

    Pixels with alpha <= cutoff are treated as transparent. Object with Z is
    a cutout format; Transparent Object preserves every non-zero alpha value.
    """
    key = str(export_mode or "").upper()
    if key in {"UNIT_MONSTER_VIDZ", "UNIT", "OBJECT_WITH_Z"}:
        return OBJECT_WITH_Z_ALPHA_THRESHOLD_BYTE
    return TRANSPARENT_ALPHA_THRESHOLD_BYTE


def alpha_threshold_for_settings(settings) -> int:
    """Resolve the alpha cutoff from exporter settings or a legacy format hint."""
    export_mode = getattr(settings, "export_mode", None) if settings is not None else None
    if export_mode:
        return alpha_threshold_for_export_mode(export_mode)
    writer_mode = str(getattr(settings, "writer_mode", "") or "").upper() if settings is not None else ""
    if writer_mode == "OBJECT_PSEUDO3D" or bool(getattr(settings, "zbuffer", False)):
        return OBJECT_WITH_Z_ALPHA_THRESHOLD_BYTE
    return TRANSPARENT_ALPHA_THRESHOLD_BYTE


def alpha_threshold_pass_value(alpha_threshold_byte: int) -> float:
    """Map the byte cutoff to Blender's inclusive pass-alpha threshold.

    The byte path discards alpha <= cutoff. Object with Z uses the half-byte
    boundary 127.5/255 == 0.5. Transparent Object explicitly uses 0.0 because
    its default export path does not build an inline height buffer.
    """
    threshold = max(0, min(255, int(alpha_threshold_byte)))
    if threshold == 0:
        return 0.0
    return (threshold + 0.5) / 255.0
