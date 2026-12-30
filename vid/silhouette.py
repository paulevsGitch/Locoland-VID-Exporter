# SPDX-License-Identifier: MIT
"""Convert a rendered ground-shadow mask into ordered 3D VID shadow points."""
from __future__ import annotations

import math

from . import shadow_points as _shadow
from . import shadow_volume as _shadow_volume


MAX_SILHOUETTE_POINTS = 255
SILHOUETTE_SAMPLE_STEP = 2
SILHOUETTE_LINE_TOLERANCE = 2.5
SILHOUETTE_MIN_TURN_DEGREES = 4.0


def trace_silhouette_mask_loops(
    width: int,
    height: int,
    shadow_mask: bytes | bytearray,
    *,
    small_hole_area: int = _shadow.SMALL_HOLE_AREA,
) -> list[tuple[list[tuple[int, int, int]], int]]:
    """Trace oriented outer and inner contours from a binary shadow mask."""
    width = int(width)
    height = int(height)
    if width <= 0 or height <= 0:
        raise ValueError("Silhouette dimensions must be positive")
    pixel_count = width * height
    if len(shadow_mask) < pixel_count:
        raise ValueError("Silhouette mask is shorter than width*height")
    work_mask = bytearray(1 if value else 0 for value in shadow_mask[:pixel_count])
    _shadow._fill_small_holes(
        work_mask, width, height, max_area=max(0, int(small_hole_area))
    )
    return _shadow._trace_boundary_loops(
        work_mask, width, height, preserve_orientation=True
    )


def sample_silhouette_boundary_pixels(
    boundary_pixels: list[tuple[int, int, int]], step: int = SILHOUETTE_SAMPLE_STEP
) -> list[tuple[int, int, int]]:
    """Sample an ordered raster contour without changing its traversal order."""
    if len(boundary_pixels) <= 3:
        return boundary_pixels[:]
    step = max(1, int(step))
    sampled = boundary_pixels[::step]
    return sampled if len(sampled) >= 3 else boundary_pixels[:]


def _projected_point(vertex: _shadow._Vertex) -> tuple[float, float]:
    return _shadow.project_vid_point_to_ground(vertex.point)


def _point_segment_distance_2d(point, start, end) -> float:
    dx = end[0] - start[0]
    dy = end[1] - start[1]
    denominator = dx * dx + dy * dy
    if denominator <= 1.0e-12:
        return math.dist(point, start)
    factor = max(
        0.0,
        min(1.0, ((point[0] - start[0]) * dx + (point[1] - start[1]) * dy) / denominator),
    )
    nearest = (start[0] + factor * dx, start[1] + factor * dy)
    return math.dist(point, nearest)


def _rdp_open_projected(vertices, projected, indices, tolerance: float) -> set[int]:
    if len(indices) <= 2:
        return set(indices)
    keep = {indices[0], indices[-1]}
    pending = [(0, len(indices) - 1)]
    while pending:
        first_position, last_position = pending.pop()
        if last_position <= first_position + 1:
            continue
        first = projected[indices[first_position]]
        last = projected[indices[last_position]]
        best_distance = -1.0
        best_position = -1
        for position in range(first_position + 1, last_position):
            distance = _point_segment_distance_2d(
                projected[indices[position]], first, last
            )
            if distance > best_distance:
                best_distance = distance
                best_position = position
        if best_position >= 0 and best_distance > tolerance:
            keep.add(indices[best_position])
            pending.append((first_position, best_position))
            pending.append((best_position, last_position))
    return keep


def _simplify_loop_projected(
    vertices: list[_shadow._Vertex], tolerance: float, min_turn_degrees: float
) -> list[_shadow._Vertex]:
    """Simplify a closed loop in the exact 2D plane where OpenLocoland draws it."""
    count = len(vertices)
    if count <= 3:
        return vertices[:]

    projected = [_projected_point(vertex) for vertex in vertices]
    anchors = {index for index, vertex in enumerate(vertices) if vertex.protected}
    candidates = [index for index in range(count) if index not in anchors]
    if not anchors:
        anchors.add(0)
    while len(anchors) < 3 and candidates:
        current = sorted(anchors)
        if len(current) == 1:
            origin = projected[current[0]]
            chosen = max(candidates, key=lambda index: math.dist(projected[index], origin))
        else:
            first = projected[current[0]]
            second = projected[current[1]]
            chosen = max(
                candidates,
                key=lambda index: _point_segment_distance_2d(projected[index], first, second),
            )
        anchors.add(chosen)
        candidates.remove(chosen)
    if len(anchors) < 3:
        return vertices[:]

    ordered_anchors = sorted(anchors)
    keep = set(anchors)
    for anchor_position, first_index in enumerate(ordered_anchors):
        last_index = ordered_anchors[(anchor_position + 1) % len(ordered_anchors)]
        indices = [first_index]
        cursor = (first_index + 1) % count
        while cursor != last_index:
            indices.append(cursor)
            cursor = (cursor + 1) % count
        indices.append(last_index)
        keep.update(_rdp_open_projected(vertices, projected, indices, tolerance))

    result = [vertex for index, vertex in enumerate(vertices) if index in keep]
    threshold = max(0.0, min(179.0, float(min_turn_degrees)))
    while len(result) > max(3, sum(1 for vertex in result if vertex.protected)):
        result_points = [_projected_point(vertex) for vertex in result]
        removable = []
        for index, vertex in enumerate(result):
            if vertex.protected:
                continue
            previous = result_points[(index - 1) % len(result_points)]
            current = result_points[index]
            following = result_points[(index + 1) % len(result_points)]
            ux, uy = current[0] - previous[0], current[1] - previous[1]
            vx, vy = following[0] - current[0], following[1] - current[1]
            u_length = math.hypot(ux, uy)
            v_length = math.hypot(vx, vy)
            if u_length <= 1.0e-12 or v_length <= 1.0e-12:
                continue
            cosine = max(-1.0, min(1.0, (ux * vx + uy * vy) / (u_length * v_length)))
            angle = math.degrees(math.acos(cosine))
            error = _point_segment_distance_2d(current, previous, following)
            if angle < threshold and error <= tolerance:
                removable.append((error, angle, index))
        if not removable:
            break
        result.pop(min(removable)[2])
    return result


def _fit_silhouette_contours_to_budget(contours, max_points: int, bridge_count: int) -> None:
    """Fit Silhouette loops to the VID limit without simplifying outside game space."""
    contour_budget = int(max_points) - 2 * int(bridge_count)
    if sum(len(contour.vertices) for contour in contours) <= contour_budget:
        return

    minimums = [
        max(3, sum(1 for vertex in contour.vertices if vertex.protected))
        for contour in contours
    ]
    minimum_total = sum(minimums)
    if minimum_total > contour_budget:
        raise ValueError(
            f"Silhouette needs at least {minimum_total + 2 * bridge_count} points, "
            f"but a VID frame allows only {max_points}. Remove tiny separate regions "
            "or simplify the shadowcaster."
        )

    working = [contour.vertices[:] for contour in contours]
    for tolerance in (2.5, 3.5, 5.0, 7.0, 9.5, 13.0, 18.0, 24.0, 32.0):
        candidates = []
        for vertices in working:
            simplified = _simplify_loop_projected(
                vertices, tolerance, SILHOUETTE_MIN_TURN_DEGREES
            )
            if _shadow_volume._loop_self_intersects(simplified):
                simplified = vertices
            candidates.append(simplified)
        if sum(len(vertices) for vertices in candidates) <= contour_budget:
            for contour, vertices in zip(contours, candidates):
                contour.vertices = vertices
            return
        working = candidates

    minimums = [
        max(3, sum(1 for vertex in vertices if vertex.protected))
        for vertices in working
    ]
    minimum_total = sum(minimums)
    if minimum_total > contour_budget:
        raise ValueError("Protected Silhouette bridge endpoints exceed the 255-point limit")

    remaining_budget = contour_budget - minimum_total
    capacities = [
        max(0, len(vertices) - minimum)
        for vertices, minimum in zip(working, minimums)
    ]
    total_capacity = sum(capacities)
    allocations = [0] * len(working)
    if remaining_budget and total_capacity:
        exact = [remaining_budget * capacity / total_capacity for capacity in capacities]
        allocations = [min(capacity, int(value)) for capacity, value in zip(capacities, exact)]
        leftover = remaining_budget - sum(allocations)
        order = sorted(
            range(len(working)),
            key=lambda index: (exact[index] - allocations[index], capacities[index]),
            reverse=True,
        )
        for index in order:
            if leftover <= 0:
                break
            if allocations[index] < capacities[index]:
                allocations[index] += 1
                leftover -= 1

    for index, contour in enumerate(contours):
        sampled = _shadow._index_sample(
            working[index], minimums[index] + allocations[index]
        )
        if _shadow_volume._loop_self_intersects(sampled):
            raise RuntimeError(
                "Silhouette cannot fit the 255-point VID budget without creating a "
                "self-intersecting projected contour. Simplify the shadowcaster."
            )
        contour.vertices = sampled


def build_silhouette_points(
    width: int,
    height: int,
    shadow_mask: bytes | bytearray,
    resolve_surface_point,
    *,
    max_points: int = MAX_SILHOUETTE_POINTS,
    sample_step: int = SILHOUETTE_SAMPLE_STEP,
    small_hole_area: int = _shadow.SMALL_HOLE_AREA,
    line_tolerance: float = SILHOUETTE_LINE_TOLERANCE,
    min_turn_degrees: float = SILHOUETTE_MIN_TURN_DEGREES,
    diagnostics: dict | None = None,
) -> list[tuple[int, int, int]]:
    """Build a 3D outline from a binary ground-shadow mask.

    ``resolve_surface_point(x, y, pixel_index)`` must return an integer-like
    ``(screen_x, source_row, projected_z)`` tuple for the highest source surface
    hit by a ray cast from the corresponding ground pixel toward the light.
    The returned point is encoded using the same game convention as Alpha-Based:
    ``(x, row + z, z)``.

    The mask tracer preserves contour winding: filled shadow boundaries are
    clockwise and enclosed holes are counter-clockwise. Separate loops are
    joined with bidirectional zero-width bridges before the shared VID 255-point
    budget is applied.
    """
    width = int(width)
    height = int(height)
    if width <= 0 or height <= 0:
        raise ValueError("Silhouette dimensions must be positive")
    pixel_count = width * height
    if len(shadow_mask) < pixel_count:
        raise ValueError("Silhouette mask is shorter than width*height")

    max_points = max(3, min(MAX_SILHOUETTE_POINTS, int(max_points)))
    sample_step = max(1, int(sample_step))
    line_tolerance = max(0.0, float(line_tolerance))
    original_mask = bytearray(1 if value else 0 for value in shadow_mask[:pixel_count])
    traced = trace_silhouette_mask_loops(
        width, height, original_mask, small_hole_area=small_hole_area
    )
    if not traced:
        return []

    stats = diagnostics if diagnostics is not None else None
    if stats is not None:
        stats.clear()
        stats.update({"samples": 0, "direct_hits": 0, "neighbor_recovered": 0, "missed": 0})

    neighbor_offsets = (
        (-1, -1), (0, -1), (1, -1),
        (-1, 0),             (1, 0),
        (-1, 1),  (0, 1),  (1, 1),
    )

    def valid_resolved(value):
        if value is None:
            return None
        try:
            if len(value) != 3:
                return None
            converted = tuple(float(component) for component in value)
        except (TypeError, ValueError, OverflowError):
            return None
        if not all(math.isfinite(component) for component in converted):
            return None
        return converted

    contours: list[_shadow._Contour] = []
    next_uid = 0
    for boundary_pixels, signed_area2 in traced:
        samples = sample_silhouette_boundary_pixels(boundary_pixels, sample_step)

        vertices: list[_shadow._Vertex] = []
        for x, y, pixel_index in samples:
            if stats is not None:
                stats["samples"] += 1
            resolved = valid_resolved(
                resolve_surface_point(int(x), int(y), int(pixel_index))
            )
            if resolved is not None:
                if stats is not None:
                    stats["direct_hits"] += 1
            else:
                # A ground-shadow edge pixel can lie between raster samples or
                # exactly on a grazing ray. Probe its eight neighbours in the
                # same shadow mask and choose the highest valid source hit.
                # Never borrow a sample from the unshadowed background.
                candidates = []
                for order, (dx, dy) in enumerate(neighbor_offsets):
                    nx, ny = int(x) + dx, int(y) + dy
                    if not (0 <= nx < width and 0 <= ny < height):
                        continue
                    ni = ny * width + nx
                    if not original_mask[ni]:
                        continue
                    candidate = valid_resolved(resolve_surface_point(nx, ny, ni))
                    if candidate is None:
                        continue
                    # Highest Z wins; deterministic neighbour order resolves ties.
                    candidates.append((candidate[2], -order, candidate))
                if candidates:
                    resolved = max(candidates, key=lambda item: (item[0], item[1]))[2]
                    if stats is not None:
                        stats["neighbor_recovered"] += 1
                elif stats is not None:
                    stats["missed"] += 1
            if resolved is None:
                continue
            try:
                sx, source_row, projected_z = (int(round(value)) for value in resolved)
            except (TypeError, ValueError, OverflowError):
                continue
            vertex = _shadow._Vertex(
                x=sx,
                y=source_row,
                z=projected_z,
                uid=next_uid + len(vertices),
            )
            if vertices and vertex.point == vertices[-1].point:
                continue
            vertices.append(vertex)

        if len(vertices) > 1 and vertices[0].point == vertices[-1].point:
            vertices.pop()
        if len(vertices) < 3:
            continue

        simplified = _simplify_loop_projected(
            vertices, line_tolerance, min_turn_degrees
        )
        if _shadow_volume._loop_self_intersects(simplified):
            simplified = _simplify_loop_projected(
                vertices, line_tolerance * 0.5, min_turn_degrees
            )
        if _shadow_volume._loop_self_intersects(simplified):
            simplified = vertices
        if len(simplified) >= 3:
            # Keep the raster winding for the 3D contour: outer loops stay
            # clockwise, holes stay counter-clockwise after surface resolution.
            contours.append(
                _shadow._Contour(vertices=simplified, area2=abs(int(signed_area2)))
            )
            next_uid += len(vertices)

    if not contours:
        return []

    root, children = _shadow_volume._build_safe_bridge_tree(contours)
    _fit_silhouette_contours_to_budget(
        contours, max_points, max(0, len(contours) - 1)
    )
    points = _shadow._build_bridged_path(contours, root, children)
    if len(points) > max_points:
        raise RuntimeError(
            f"Silhouette optimizer produced {len(points)} points; maximum is {max_points}"
        )
    for point in points:
        if len(point) != 3 or any(
            not math.isfinite(float(value)) or value < -32768 or value > 32767
            for value in point
        ):
            raise ValueError("Silhouette point coordinates must be finite signed 16-bit integers")
    return points
