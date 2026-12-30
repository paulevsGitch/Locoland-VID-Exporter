# SPDX-License-Identifier: MIT
"""Fixed export profiles for the Locoland VID resource format.

Only the two profiles used by Locoland's sprite workflow are exposed:
Object with Z (P8 + inline VID-Z) and Transparent Object (A8P8).
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ExportModeDef:
    """Immutable description of one supported Locoland VID profile."""

    key: str
    label: str
    pixel_format: str
    mesh: str
    writer_mode: str
    zbuffer: bool
    format_flags: str


EXPORT_MODES: tuple[ExportModeDef, ...] = (
    ExportModeDef(
        key="UNIT_MONSTER_VIDZ",
        label="Object with Z",
        pixel_format="P8",
        mesh="REAL",
        writer_mode="OBJECT_PSEUDO3D",
        zbuffer=True,
        format_flags="0x001D",
    ),
    ExportModeDef(
        key="PROJECTILE_FX_ALPHA",
        label="Transparent Object",
        pixel_format="A8P8",
        mesh="VERT_PLANE",
        writer_mode="SAFE_SPRITE_BASELINE",
        zbuffer=False,
        format_flags="0x001B",
    ),
)

EXPORT_MODE_BY_KEY = {mode.key: mode for mode in EXPORT_MODES}
EXPORT_MODE_UI_ALIASES = {
    "UNIT": "UNIT_MONSTER_VIDZ",
    "OBJECT_WITH_Z": "UNIT_MONSTER_VIDZ",
    "PROJECTILE_ALPHA": "PROJECTILE_FX_ALPHA",
    "TRANSPARENT_OBJECT": "PROJECTILE_FX_ALPHA",
}
USER_EXPORT_MODE_KEYS = tuple(mode.key for mode in EXPORT_MODES)


def canonical_export_mode_key(key: str) -> str:
    """Resolve legacy saved-scene identifiers to the current preset key."""
    value = str(key or "")
    return EXPORT_MODE_UI_ALIASES.get(value, value)


def enum_items_export_modes():
    """Return Blender enum items for the two supported Locoland profiles."""
    return [
        (mode.key, mode.label, f"Locoland VID {mode.format_flags}", index)
        for index, mode in enumerate(EXPORT_MODES)
    ]


def apply_export_mode(settings, key: str) -> ExportModeDef:
    """Apply the exact pixel format and writer flags required by a profile."""
    mode_key = canonical_export_mode_key(key)
    mode = EXPORT_MODE_BY_KEY.get(mode_key)
    if mode is None:
        raise ValueError(f"Unknown Locoland VID preset: {key}")

    # The export preflight calls this function for every render. Reassigning
    # the same enum can invoke its update callback and reset user-owned options
    # (notably VID Shadow Points). Only a real preset change may trigger it.
    current_key = canonical_export_mode_key(getattr(settings, "export_mode", ""))
    if current_key != mode.key:
        settings.export_mode = mode.key
    settings.mesh = mode.mesh
    settings.pixel_format = mode.pixel_format
    settings.writer_mode = mode.writer_mode
    settings.zbuffer = mode.zbuffer

    return mode


