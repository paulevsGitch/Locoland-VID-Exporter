# SPDX-License-Identifier: MIT
from __future__ import annotations

from dataclasses import dataclass
from collections import Counter


@dataclass
class QuantizedImage:
    width: int
    height: int
    indices: bytearray
    alpha: bytearray | None
    palette_bgra: bytes


def build_default_palette_bgra() -> list[tuple[int, int, int, int]]:
    """Return 256 BGRA entries.

    Entry 0 is transparent black. Entries 1..216 form a 6x6x6 RGB cube;
    the remaining entries are a grayscale ramp. This is deterministic and does
    not require Pillow, which is not guaranteed in Blender installations.
    """
    entries: list[tuple[int, int, int, int]] = [(0, 0, 0, 0)]
    levels = [0, 51, 102, 153, 204, 255]
    for r in levels:
        for g in levels:
            for b in levels:
                entries.append((b, g, r, 255))
    remaining = 256 - len(entries)
    for i in range(remaining):
        v = int(round(i * 255 / max(1, remaining - 1)))
        entries.append((v, v, v, 255))
    return entries[:256]


_DEFAULT_ENTRIES = build_default_palette_bgra()
_DEFAULT_BYTES = bytes([c for entry in _DEFAULT_ENTRIES for c in entry])


def default_palette_bytes() -> bytes:
    return _DEFAULT_BYTES


def _entries_from_bgra_bytes(palette_bgra: bytes | bytearray | None) -> list[tuple[int, int, int, int]]:
    if not palette_bgra:
        return list(_DEFAULT_ENTRIES)
    if len(palette_bgra) < 1024:
        raise ValueError("Palette must contain 256 BGRA entries")
    entries = []
    for i in range(256):
        b = int(palette_bgra[i * 4 + 0])
        g = int(palette_bgra[i * 4 + 1])
        r = int(palette_bgra[i * 4 + 2])
        a = int(palette_bgra[i * 4 + 3])
        entries.append((b, g, r, a))
    return entries



def _clamp8(v: float) -> int:
    return max(0, min(255, int(round(float(v)))))


def _rgb_luma(c: tuple[int, int, int, int]) -> int:
    r, g, b, _a = c
    return int(r) * 30 + int(g) * 59 + int(b) * 11


def _weighted_average_color(items: list[tuple[int, int, int, int, int]], alpha_palette: bool) -> tuple[int, int, int, int]:
    total = sum(max(1, int(freq)) for _r, _g, _b, _a, freq in items)
    if total <= 0:
        return (0, 0, 0, 255)
    r = sum(int(r) * int(freq) for r, _g, _b, _a, freq in items) / total
    g = sum(int(g) * int(freq) for _r, g, _b, _a, freq in items) / total
    b = sum(int(b) * int(freq) for _r, _g, b, _a, freq in items) / total
    if alpha_palette:
        a = sum(int(a) * int(freq) for _r, _g, _b, a, freq in items) / total
    else:
        a = 255
    return (_clamp8(r), _clamp8(g), _clamp8(b), _clamp8(a))


def _median_cut_palette_colors(
    hist: Counter[tuple[int, int, int, int]],
    target: int,
    alpha_palette: bool,
) -> list[tuple[int, int, int, int]]:
    """Quantize a complete color histogram with a weighted median-cut palette.

    All RGB channels participate in the split score. For alpha-bearing palettes,
    alpha is a fourth channel so partially transparent colors are not collapsed
    solely because their RGB values are similar.
    """
    if target <= 0 or not hist:
        return []
    boxes = [[(r, g, b, a, int(freq))
              for (r, g, b, a), freq in hist.items() if int(freq) > 0]]
    if not boxes[0]:
        return []

    def weight(box):
        return sum(item[4] for item in box)

    def channel_range(box):
        channels = range(4) if alpha_palette else range(3)
        return max(
            ((max(item[ch] for item in box) - min(item[ch] for item in box), ch)
             for ch in channels),
            key=lambda pair: pair[0],
        )

    while len(boxes) < target:
        chosen = -1
        score_best = -1
        channel_best = 0
        for index, box in enumerate(boxes):
            if len(box) < 2:
                continue
            spread, channel = channel_range(box)
            score = spread * max(1, weight(box))
            if score > score_best:
                chosen, score_best, channel_best = index, score, channel
        if chosen < 0:
            break

        box = boxes.pop(chosen)
        box.sort(key=lambda item: (item[channel_best], item[4],
                                   _rgb_luma((item[0], item[1], item[2], item[3]))))
        half = max(1, weight(box) // 2)
        cumulative = 0
        cut = 1
        for index, item in enumerate(box):
            cumulative += item[4]
            if cumulative >= half:
                cut = max(1, min(len(box) - 1, index + 1))
                break
        boxes.extend((box[:cut], box[cut:]))

    colors = [_weighted_average_color(box, alpha_palette) for box in boxes]
    colors.sort(key=lambda c: (_rgb_luma(c), c[0], c[1], c[2], c[3]))
    return colors[:target]



def _color_distance(color: tuple[int, int, int, int],
                    center: tuple[int, int, int, int],
                    alpha_palette: bool) -> int:
    """Squared distance matching the palette lookup's RGB(A) weighting."""
    dr = color[0] - center[0]
    dg = color[1] - center[1]
    db = color[2] - center[2]
    distance = dr * dr + dg * dg + db * db
    if alpha_palette:
        da = color[3] - center[3]
        distance += da * da * 2
    return distance


def _refine_palette_centers(
    hist: Counter[tuple[int, int, int, int]],
    initial: list[tuple[int, int, int, int]],
    alpha_palette: bool,
    iterations: int = 8,
) -> list[tuple[int, int, int, int]]:
    """Refine median-cut centers with weighted k-means over the full histogram."""
    centers = list(initial)
    if not centers:
        return centers
    colors = list(hist.items())
    for _ in range(max(1, int(iterations))):
        sums = [[0, 0, 0, 0, 0] for _center in centers]
        for color, frequency in colors:
            best_index = min(
                range(len(centers)),
                key=lambda index: _color_distance(color, centers[index], alpha_palette),
            )
            row = sums[best_index]
            weight = int(frequency)
            row[0] += color[0] * weight
            row[1] += color[1] * weight
            row[2] += color[2] * weight
            row[3] += color[3] * weight
            row[4] += weight
        updated = []
        for old, row in zip(centers, sums):
            if row[4] <= 0:
                updated.append(old)
                continue
            updated.append((
                _clamp8(row[0] / row[4]),
                _clamp8(row[1] / row[4]),
                _clamp8(row[2] / row[4]),
                _clamp8(row[3] / row[4]) if alpha_palette else 255,
            ))
        if updated == centers:
            break
        centers = updated
    centers.sort(key=lambda c: (_rgb_luma(c), c[0], c[1], c[2], c[3]))
    return centers

def build_adaptive_palette_bgra(
    width: int,
    height: int,
    rgba_frames: list[bytes | bytearray | list[tuple[int, int, int, int]]],
    alpha_threshold: int = 0,
    alpha_palette: bool = False,
) -> bytes:
    """Build a shared, full-frame 256-entry BGRA palette for Locoland VID.

    Palette index zero is reserved for transparent pixels. Up to 255 distinct
    visible colors are copied exactly. For larger sets, a frequency-weighted
    median-cut palette is refined with weighted k-means. Every source pixel in
    every output frame contributes to the histogram; no sampling is performed.
    """
    if width <= 0 or height <= 0:
        raise ValueError("Palette dimensions must be positive")
    pixel_count = int(width) * int(height)
    if not rgba_frames:
        raise ValueError("At least one RGBA frame is required to build a palette")

    histogram: Counter[tuple[int, int, int, int]] = Counter()

    def add_pixel(r: int, g: int, b: int, a: int) -> None:
        if a <= alpha_threshold:
            return
        histogram[(int(r), int(g), int(b), int(a) if alpha_palette else 255)] += 1

    for frame_index, frame in enumerate(rgba_frames, start=1):
        if isinstance(frame, (bytes, bytearray)):
            if len(frame) != pixel_count * 4:
                raise ValueError(
                    f"RGBA frame {frame_index} has {len(frame)} bytes; "
                    f"expected {pixel_count * 4}"
                )
            for offset in range(0, len(frame), 4):
                add_pixel(frame[offset], frame[offset + 1], frame[offset + 2], frame[offset + 3])
        else:
            if len(frame) != pixel_count:
                raise ValueError(
                    f"RGBA frame {frame_index} has {len(frame)} pixels; expected {pixel_count}"
                )
            for pixel in frame:
                if len(pixel) != 4:
                    raise ValueError("Every RGBA pixel must contain four channels")
                r, g, b, a = (max(0, min(255, int(value))) for value in pixel)
                add_pixel(r, g, b, a)

    visible_colors = sorted(
        histogram.items(),
        key=lambda item: (
            _rgb_luma(item[0]), item[0][0], item[0][1],
            item[0][2], item[0][3], -item[1],
        ),
    )
    if len(visible_colors) <= 255:
        colors = [color for color, _frequency in visible_colors]
    else:
        median_cut = _median_cut_palette_colors(histogram, 255, alpha_palette)
        colors = _refine_palette_centers(histogram, median_cut, alpha_palette)

    rgba_entries: list[tuple[int, int, int, int]] = [(0, 0, 0, 0)]
    rgba_entries.extend(
        (r, g, b, a if alpha_palette else 255) for r, g, b, a in colors[:255]
    )

    # Unused slots duplicate the final valid entry. They cannot introduce a new
    # artificial gray color that might attract nearest-color matching.
    filler = rgba_entries[-1] if len(rgba_entries) > 1 else (0, 0, 0, 255)
    while len(rgba_entries) < 256:
        rgba_entries.append(filler)

    bgra_entries = [
        (b, g, r, a if alpha_palette or index == 0 else 255)
        for index, (r, g, b, a) in enumerate(rgba_entries[:256])
    ]
    return bytes(channel for entry in bgra_entries for channel in entry)

def nearest_palette_index(r: int, g: int, b: int, a: int | None = None,
                          entries: list[tuple[int, int, int, int]] | None = None,
                          cache: dict[tuple[int, int, int, int | None], int] | None = None) -> int:
    if entries is None:
        entries = _DEFAULT_ENTRIES
    # Cache by exact 8-bit RGB. Render output often has repeated material colors.
    key = (int(r), int(g), int(b), int(a) if a is not None else None)
    if cache is not None and key in cache:
        return cache[key]
    best_i = 1
    best_d = 1 << 62
    # Skip transparent index 0. It is reserved for fully transparent pixels.
    for i in range(1, 256):
        pb, pg, pr, pa = entries[i]
        d = _color_distance(
            (int(r), int(g), int(b), int(a) if a is not None else 255),
            (pr, pg, pb, pa),
            a is not None,
        )
        if d < best_d:
            best_d = d
            best_i = i
            if d == 0:
                break
    if cache is not None:
        cache[key] = best_i
    return best_i


def quantize_rgba(width: int, height: int, rgba: list[tuple[int, int, int, int]] | bytes | bytearray,
                  alpha_palette: bool = False, alpha_threshold: int = 0,
                  palette_bgra: bytes | bytearray | None = None) -> QuantizedImage:
    """Quantize RGBA data to Locoland palette indices.

    Input may be an iterable/list of (r,g,b,a) tuples or a flat RGBA byte buffer.
    If palette_bgra is provided, it is used for nearest-color lookup.
    """
    count = width * height
    indices = bytearray(count)
    alphas = bytearray(count) if alpha_palette else None
    pal = bytes(palette_bgra) if palette_bgra is not None else default_palette_bytes()
    entries = _entries_from_bgra_bytes(pal)
    cache: dict[tuple[int, int, int, int | None], int] = {}

    if isinstance(rgba, (bytes, bytearray)):
        if len(rgba) < count * 4:
            raise ValueError("RGBA byte buffer is shorter than width*height*4")
        for i in range(count):
            r = int(rgba[i * 4 + 0])
            g = int(rgba[i * 4 + 1])
            b = int(rgba[i * 4 + 2])
            a = int(rgba[i * 4 + 3])
            if a <= alpha_threshold:
                indices[i] = 0
                if alphas is not None:
                    alphas[i] = 0
            else:
                indices[i] = nearest_palette_index(r, g, b, a if alpha_palette else None, entries, cache)
                if alphas is not None:
                    alphas[i] = a
    else:
        for i, px in enumerate(rgba):
            if i >= count:
                break
            r, g, b, a = [max(0, min(255, int(v))) for v in px]
            if a <= alpha_threshold:
                indices[i] = 0
                if alphas is not None:
                    alphas[i] = 0
            else:
                indices[i] = nearest_palette_index(r, g, b, a if alpha_palette else None, entries, cache)
                if alphas is not None:
                    alphas[i] = a
    return QuantizedImage(width, height, indices, alphas, pal)
