# SPDX-License-Identifier: MIT
"""Write the two bitmap VID profiles supported by Locoland."""
from __future__ import annotations

import os
import struct
from dataclasses import dataclass, field
from typing import Iterable

from ..export_modes import canonical_export_mode_key
from .palette import QuantizedImage, build_adaptive_palette_bgra, quantize_rgba
from .resource import ResFile
from .constants import alpha_threshold_for_export_mode


@dataclass
class VidBuildResult:
    """Result metadata returned to Blender operators after a successful export."""

    path: str
    frame_count: int
    width: int
    height: int
    message: str
    warnings: list[str] = field(default_factory=list)


def _rgba_bytes(frame: bytes | bytearray | Iterable[tuple[int, int, int, int]],
                width: int, height: int) -> bytes:
    """Normalize a frame to a tightly packed, top-to-bottom RGBA byte buffer."""
    expected = int(width) * int(height) * 4
    if isinstance(frame, (bytes, bytearray)):
        data = bytes(frame)
    else:
        output = bytearray()
        for pixel in frame:
            if len(pixel) != 4:
                raise ValueError("Every RGBA pixel must contain four channels")
            output.extend(max(0, min(255, int(channel))) for channel in pixel)
        data = bytes(output)
    if len(data) != expected:
        raise ValueError(f"RGBA frame has {len(data)} bytes; expected {expected}")
    return data


def _is_visible(image: QuantizedImage, index: int) -> bool:
    """Return whether the pixel is encoded rather than represented as a skip."""
    if image.indices[index] == 0:
        return False
    return image.alpha is None or image.alpha[index] > 0


def _visible_bbox(image: QuantizedImage) -> tuple[int, int, int, int] | None:
    """Return the visible frame bounds as (left, top, right, bottom-exclusive)."""
    width, height = image.width, image.height
    left, top, right, bottom = width, height, -1, -1
    for y in range(height):
        row = y * width
        for x in range(width):
            if not _is_visible(image, row + x):
                continue
            left = min(left, x)
            top = min(top, y)
            right = max(right, x + 1)
            bottom = max(bottom, y + 1)
    return None if right < 0 else (left, top, right, bottom)


def _z_word(zframe: bytes | bytearray, pixel_index: int) -> int:
    offset = pixel_index * 2
    return int(zframe[offset]) | (int(zframe[offset + 1]) << 8)


def _emit_skip_only(stream: bytearray, skip: int) -> None:
    """Encode a transparent run longer than the one-byte skip field."""
    while skip > 0:
        count = min(skip, 255)
        stream.extend((count, 0))
        skip -= count


def _normalize_shadow_points(
    points: Iterable[tuple[int, int, int]] | None,
) -> list[tuple[int, int, int]]:
    """Validate and normalize one frame's ordered signed XYZ shadow outline."""
    normalized: list[tuple[int, int, int]] = []
    for point in points or ():
        if len(point) != 3:
            raise ValueError("Every shadow point must contain x, y, and z")
        values = tuple(int(value) for value in point)
        if any(value < -32768 or value > 32767 for value in values):
            raise ValueError("Shadow point coordinates must fit signed 16-bit values")
        normalized.append(values)
        if len(normalized) > 255:
            raise ValueError("Locoland shadow outlines are limited to 255 points per frame")
    return normalized


def _encode_data_frame(
    image: QuantizedImage,
    zframe: bytes | bytearray | None,
    include_z: bool,
    shadow_points: Iterable[tuple[int, int, int]] | None = None,
) -> bytes:
    """Encode one DATA frame, including its optional ordered shadow outline.

    The frame header stores a signed WORD point count followed by signed
    ``(x, y, z)`` WORD triplets, then the existing ``top`` and ``height`` WORDs.
    The bitmap rows retain the original transparent-skip RLE representation.
    For Object with Z, each run's little-endian depth words precede palette
    indices. Every row ends with a zero/zero pair.
    """
    width, height = image.width, image.height
    points = _normalize_shadow_points(shadow_points)
    raw = bytearray(struct.pack("<h", len(points)))
    for point in points:
        raw.extend(struct.pack("<3h", *point))

    bounds = _visible_bbox(image)
    if bounds is None:
        raw.extend(struct.pack("<HH", 0, 0))
        return struct.pack("<I", len(raw)) + bytes(raw)

    _left, top, _right, bottom = bounds
    sprite_height = bottom - top
    raw.extend(struct.pack("<HH", top, sprite_height))

    for y in range(top, bottom):
        x = 0
        row_start = y * width
        while x < width:
            skip_start = x
            while x < width and not _is_visible(image, row_start + x):
                x += 1
            skip = x - skip_start
            if x >= width:
                if skip:
                    _emit_skip_only(raw, skip)
                break

            while skip > 255:
                raw.extend((255, 0))
                skip -= 255

            run_start = x
            run_length = 0
            while x < width and run_length < 255 and _is_visible(image, row_start + x):
                x += 1
                run_length += 1

            raw.extend((skip, run_length))
            if include_z:
                assert zframe is not None
                for pixel_x in range(run_start, run_start + run_length):
                    raw.extend(struct.pack("<H", _z_word(zframe, row_start + pixel_x)))
            raw.extend(image.indices[row_start + run_start:row_start + run_start + run_length])

        raw.extend((0, 0))

    return struct.pack("<I", len(raw)) + bytes(raw)


def _head_type(profile: str) -> int:
    """Return the exact HEAD flag word used by the two supported Locoland types."""
    if profile == "UNIT_MONSTER_VIDZ":
        # Texture + Z-buffer + palette + new-version.
        return 0x001D
    if profile == "PROJECTILE_FX_ALPHA":
        # Texture + alpha + palette + new-version.
        return 0x001B
    raise ValueError(f"Unsupported Locoland export profile: {profile}")


def write_locoland_vid(path: str, settings,
                  rgba_frames: Iterable[bytes | bytearray | Iterable[tuple[int, int, int, int]]],
                  width: int, height: int,
                  zword_frames: Iterable[bytes | bytearray] | None = None,
                  *,
                  shadow_point_frames: Iterable[Iterable[tuple[int, int, int]]] | None = None,
                  temp_dir: str | None = None) -> VidBuildResult:
    """Create a Locoland VID containing HEAD, PAL and DATA only.

    Palettes are shared across all frames so colors remain stable throughout an
    animation. No validation reports, image previews, or sidecar files are
    generated. When supplied, ``temp_dir`` is reused for the atomic staging file,
    keeping the entire export inside one temporary directory.
    """
    width, height = int(width), int(height)
    if width <= 0 or height <= 0 or width > 4096 or height > 4096:
        raise ValueError(f"Invalid VID dimensions: {width}x{height}")

    profile = canonical_export_mode_key(str(getattr(settings, "export_mode", "")))
    head_type = _head_type(profile)
    include_z = profile == "UNIT_MONSTER_VIDZ"
    alpha_threshold = alpha_threshold_for_export_mode(profile)

    frames = [_rgba_bytes(frame, width, height) for frame in rgba_frames]
    if not frames:
        raise ValueError("No image frames were supplied for VID export")
    if len(frames) > 0xFFFF:
        raise ValueError("VID frame count exceeds the HEAD WORD limit (65535)")

    zframes = list(zword_frames) if zword_frames is not None else []
    shadowframes = (
        [list(frame or ()) for frame in shadow_point_frames]
        if shadow_point_frames is not None else [[] for _ in frames]
    )
    if len(shadowframes) != len(frames):
        raise ValueError(
            "Shadow point frame count must match the color frame count "
            f"(got {len(shadowframes)} shadow frames for {len(frames)} color frames)"
        )
    # Validate point counts and signed coordinate ranges before palette work or
    # writing any output so a malformed frame cannot leave a partial VID.
    shadowframes = [_normalize_shadow_points(frame) for frame in shadowframes]

    pixel_count = width * height
    if include_z:
        if len(zframes) != len(frames):
            raise ValueError(
                "Object with Z requires one depth buffer per color frame "
                f"(got {len(zframes)} depth frames for {len(frames)} color frames)"
            )
        for frame_number, zframe in enumerate(zframes, start=1):
            if len(zframe) < pixel_count * 2:
                raise ValueError(
                    f"Depth buffer {frame_number} is too short: "
                    f"{len(zframe)} bytes for {pixel_count} pixels"
                )
    elif zframes:
        raise ValueError("Transparent Object does not support inline VID-Z data")

    alpha_palette = profile == "PROJECTILE_FX_ALPHA"
    # The complete set of output frames is passed into the palette builder; no
    # frame sampling means small highlights and rare colors are not discarded.
    palette = build_adaptive_palette_bgra(
        width, height, frames, alpha_threshold=alpha_threshold,
        alpha_palette=alpha_palette
    )
    if len(palette) != 1024:
        raise ValueError(f"Palette builder returned {len(palette)} bytes; expected 1024")

    quantized_frames = [
        quantize_rgba(
            width, height, frame,
            alpha_palette=alpha_palette,
            alpha_threshold=alpha_threshold,
            palette_bgra=palette,
        )
        for frame in frames
    ]
    data_frames = [
        _encode_data_frame(
            image,
            zframes[index] if include_z else None,
            include_z,
            shadowframes[index],
        )
        for index, image in enumerate(quantized_frames)
    ]

    frame_speed = max(1, min(0xFFFF, int(getattr(settings, "frame_speed", 42))))
    head = struct.pack("<HHHHH", head_type, frame_speed, len(frames), width, height)

    resource = ResFile(b"VID ")
    resource.add_section(b"HEAD", [head])
    resource.add_section(b"PAL ", [palette])
    resource.add_section(b"DATA", data_frames)

    output_path = os.path.abspath(os.path.expanduser(path))
    if not output_path.lower().endswith(".vid"):
        output_path += ".vid"
    resource.write(output_path, temp_dir=temp_dir)

    description = "Object with Z" if include_z else "Transparent Object"
    return VidBuildResult(
        path=output_path,
        frame_count=len(frames),
        width=width,
        height=height,
        message=f"Locoland VID written ({description}): {os.path.basename(output_path)}",
    )
