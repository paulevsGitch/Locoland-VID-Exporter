# SPDX-License-Identifier: MIT
"""Build sparse, ordered 3D VID shadow outlines from alpha and Position buffers."""
from __future__ import annotations

from array import array
from dataclasses import dataclass
import math
from .constants import VID_ALPHA_THRESHOLD_BYTE


ALPHA_THRESHOLD = VID_ALPHA_THRESHOLD_BYTE
MAX_SHADOW_POINTS = 255
GROUND_PROJECTION_X = 0.35
GROUND_PROJECTION_Y = -0.70
SMALL_HOLE_AREA = 8
OUTLINE_SAMPLE_STEP = 3
SHADOW_LINE_TOLERANCE = 3.5
MIN_TURN_DEGREES = 5.0

_BACKGROUND_NEIGHBOURS = (
    (-1, -1), (0, -1), (1, -1),
    (-1, 0),            (1, 0),
    (-1, 1),  (0, 1),  (1, 1),
)


def project_vid_point_to_ground(point) -> tuple[float, float]:
    """Apply OpenLocoland's ground projection to a stored VID ``(x, y, z)`` point."""
    x, y, z = (float(component) for component in point)
    if not all(math.isfinite(value) for value in (x, y, z)):
        raise ValueError("VID shadow point coordinates must be finite")
    return (
        x + GROUND_PROJECTION_X * z,
        y + GROUND_PROJECTION_Y * z,
    )


@dataclass
class _Vertex:
    """One visible outline pixel. ``y`` is its source image row."""

    x: int
    y: int
    z: int
    uid: int
    protected: bool = False

    @property
    def point(self) -> tuple[int, int, int]:
        """Return the VID coordinate, not the source image coordinate.

        The game expects a shadow point as (x, row + z, z). The Y coordinate
        therefore names the ground position below the visible pixel. The game
        later projects it using its own sun direction.
        """
        return self.x, self.y + self.z, self.z


@dataclass
class _Contour:
    vertices: list[_Vertex]
    area2: int


def _read_u16(data: bytes | bytearray, index: int) -> int:
    offset = index * 2
    return int(data[offset]) | (int(data[offset + 1]) << 8)


def _z_from_word(word: int) -> int:
    """Decode the game-compatible height: depth / 8 - 128 (integer division)."""
    value = (int(word) >> 3) - 128
    return max(-32768, min(32767, value))


def _fill_small_holes(mask: bytearray, width: int, height: int,
                      max_area: int = SMALL_HOLE_AREA) -> int:
    """Fill enclosed background components no larger than ``max_area`` pixels."""
    total = width * height
    visited = bytearray(total)
    filled = 0

    for seed in range(total):
        if mask[seed] or visited[seed]:
            continue
        component = array("I", (seed,))
        visited[seed] = 1
        touches_frame = False
        cursor = 0
        while cursor < len(component):
            index = component[cursor]
            cursor += 1
            x = index % width
            y = index // width
            if x == 0 or y == 0 or x == width - 1 or y == height - 1:
                touches_frame = True
            for dx, dy in _BACKGROUND_NEIGHBOURS:
                nx, ny = x + dx, y + dy
                if nx < 0 or nx >= width or ny < 0 or ny >= height:
                    continue
                neighbour = ny * width + nx
                if not mask[neighbour] and not visited[neighbour]:
                    visited[neighbour] = 1
                    component.append(neighbour)

        if not touches_frame and len(component) <= max(0, int(max_area)):
            for index in component:
                mask[index] = 1
            filled += len(component)
    return filled


def _trace_boundary_loops(
    mask: bytearray, width: int, height: int, *, preserve_orientation: bool = False
) -> list[tuple[list[tuple[int, int, int]], int]]:
    """Trace every outer/inner pixel boundary and return boundary pixel centres.

    The boundary is first traced on pixel-cell edges so disconnected islands and
    holes remain separate. Each edge is then mapped back to its adjacent visible
    pixel. Consecutive duplicates are removed, producing the same kind of
    clockwise pixel outline used by the game's own conversion tools.
    """
    edges: list[tuple[tuple[int, int], tuple[int, int], int, int]] = []
    outgoing: dict[tuple[int, int], list[int]] = {}

    def add_edge(start, end, direction: int, pixel_index: int) -> None:
        edge_id = len(edges)
        edges.append((start, end, direction, pixel_index))
        outgoing.setdefault(start, []).append(edge_id)

    for y in range(height):
        row = y * width
        for x in range(width):
            index = row + x
            if not mask[index]:
                continue
            left, right = 2 * x - 1, 2 * x + 1
            top, bottom = 2 * y - 1, 2 * y + 1
            if y == 0 or not mask[index - width]:
                add_edge((left, top), (right, top), 0, index)
            if x == width - 1 or not mask[index + 1]:
                add_edge((right, top), (right, bottom), 1, index)
            if y == height - 1 or not mask[index + width]:
                add_edge((right, bottom), (left, bottom), 2, index)
            if x == 0 or not mask[index - 1]:
                add_edge((left, bottom), (left, top), 3, index)

    if not edges:
        return []

    # The filled pixel stays on the right of each directed edge. In image
    # coordinates (Y grows down), positive shoelace area is clockwise.
    turn_priority = {1: 0, 0: 1, 3: 2, 2: 3}
    visited = bytearray(len(edges))
    loops: list[tuple[list[tuple[int, int, int]], int]] = []

    for start_edge in range(len(edges)):
        if visited[start_edge]:
            continue
        loop_edges: list[int] = []
        edge_id = start_edge
        for _ in range(len(edges) + 1):
            if visited[edge_id]:
                break
            visited[edge_id] = 1
            loop_edges.append(edge_id)
            _start, end_vertex, direction, _pixel = edges[edge_id]
            candidates = [candidate for candidate in outgoing.get(end_vertex, ())
                          if not visited[candidate] or candidate == start_edge]
            if not candidates:
                break
            edge_id = min(
                candidates,
                key=lambda candidate: turn_priority[(edges[candidate][2] - direction) % 4],
            )
            if edge_id == start_edge:
                break

        if len(loop_edges) < 3 or edge_id != start_edge:
            continue

        corners = [edges[item][0] for item in loop_edges]
        area2 = 0
        for index, (x1, y1) in enumerate(corners):
            x2, y2 = corners[(index + 1) % len(corners)]
            area2 += x1 * y2 - x2 * y1

        pixels: list[tuple[int, int, int]] = []
        for item in loop_edges:
            pixel_index = edges[item][3]
            pixel_x = pixel_index % width
            pixel_y = pixel_index // width
            value = (pixel_x, pixel_y, pixel_index)
            if not pixels or value[:2] != pixels[-1][:2]:
                pixels.append(value)
        if len(pixels) > 1 and pixels[0][:2] == pixels[-1][:2]:
            pixels.pop()

        # Alpha-Based keeps its historical clockwise-only convention. Silhouette
        # mode preserves the raster tracer's winding: outer regions clockwise,
        # inner holes counter-clockwise.
        if area2 < 0 and not preserve_orientation:
            pixels.reverse()
        if len(pixels) >= 3:
            loops.append((pixels, int(area2) if preserve_orientation else abs(area2)))

    loops.sort(key=lambda item: item[1], reverse=True)
    return loops


def _point_segment_distance(point: tuple[float, float, float],
                            start: tuple[float, float, float],
                            end: tuple[float, float, float]) -> float:
    """Shortest 3D distance from a point to a finite segment."""
    dx = end[0] - start[0]
    dy = end[1] - start[1]
    dz = end[2] - start[2]
    denominator = dx * dx + dy * dy + dz * dz
    if denominator <= 1e-12:
        return math.dist(point, start)
    px = point[0] - start[0]
    py = point[1] - start[1]
    pz = point[2] - start[2]
    factor = max(0.0, min(1.0, (px * dx + py * dy + pz * dz) / denominator))
    nearest = (start[0] + factor * dx,
               start[1] + factor * dy,
               start[2] + factor * dz)
    return math.dist(point, nearest)


def _rdp_open_indices(vertices: list[_Vertex], indices: list[int],
                      tolerance: float) -> set[int]:
    """Return indices retained by a 3D Ramer-Douglas-Peucker pass."""
    if len(indices) <= 2:
        return set(indices)
    keep = {indices[0], indices[-1]}
    pending = [(0, len(indices) - 1)]
    while pending:
        first_pos, last_pos = pending.pop()
        if last_pos <= first_pos + 1:
            continue
        first = vertices[indices[first_pos]].point
        last = vertices[indices[last_pos]].point
        best_distance = -1.0
        best_pos = -1
        for position in range(first_pos + 1, last_pos):
            current = vertices[indices[position]].point
            distance = _point_segment_distance(current, first, last)
            if distance > best_distance:
                best_distance = distance
                best_pos = position
        if best_pos >= 0 and best_distance > tolerance:
            keep.add(indices[best_pos])
            pending.append((first_pos, best_pos))
            pending.append((best_pos, last_pos))
    return keep


def _simplify_loop_3d(vertices: list[_Vertex], tolerance: float) -> list[_Vertex]:
    """Simplify a closed 3D contour while retaining protected bridge anchors.

    RDP measures true 3D distance to a segment, so diagonal pixel stair-steps and
    nearly straight edges collapse without flattening genuine height changes.
    The loop is split at three mandatory anchors to avoid the closed-loop RDP
    degeneracy where the first and last points are the same.
    """
    count = len(vertices)
    if count <= 3:
        return vertices[:]

    anchors = {index for index, vertex in enumerate(vertices) if vertex.protected}
    candidates = [index for index in range(count) if index not in anchors]

    if not anchors:
        anchors.add(0)
    while len(anchors) < 3 and candidates:
        current_anchors = sorted(anchors)
        if len(current_anchors) == 1:
            origin = vertices[current_anchors[0]].point
            chosen = max(candidates, key=lambda index: math.dist(vertices[index].point, origin))
        else:
            first = vertices[current_anchors[0]].point
            second = vertices[current_anchors[1]].point
            chosen = max(
                candidates,
                key=lambda index: _point_segment_distance(vertices[index].point, first, second),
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
        keep.update(_rdp_open_indices(vertices, indices, max(0.0, float(tolerance))))

    return [vertex for index, vertex in enumerate(vertices) if index in keep]


def _sample_outline(vertices: list[_Vertex], step: int = OUTLINE_SAMPLE_STEP) -> list[_Vertex]:
    """Take approximately every ``step``-th outline pixel, like the game tool."""
    if len(vertices) <= 3:
        return vertices[:]
    step = max(1, int(step))
    sampled = vertices[::step]
    if len(sampled) < 3:
        return vertices[:]
    return sampled


def _turn_deviation_degrees(previous: _Vertex, current: _Vertex,
                            following: _Vertex) -> float:
    """Return the 3D direction change at a contour vertex (0 means straight)."""
    a, b, c = previous.point, current.point, following.point
    ux, uy, uz = b[0] - a[0], b[1] - a[1], b[2] - a[2]
    vx, vy, vz = c[0] - b[0], c[1] - b[1], c[2] - b[2]
    u_len = math.sqrt(ux * ux + uy * uy + uz * uz)
    v_len = math.sqrt(vx * vx + vy * vy + vz * vz)
    if u_len <= 1e-12 or v_len <= 1e-12:
        return 180.0
    cosine = (ux * vx + uy * vy + uz * vz) / (u_len * v_len)
    cosine = max(-1.0, min(1.0, cosine))
    return math.degrees(math.acos(cosine))


def _simplify_low_turn_vertices(vertices: list[_Vertex], tolerance: float,
                                threshold_degrees: float = MIN_TURN_DEGREES) -> list[_Vertex]:
    """Remove low-turn points only when their 3D line error is also bounded."""
    result = vertices[:]
    threshold = max(0.0, min(179.0, float(threshold_degrees)))
    while len(result) > max(3, sum(1 for item in result if item.protected)):
        count = len(result)
        removable = []
        for index, vertex in enumerate(result):
            if vertex.protected:
                continue
            previous = result[(index - 1) % count]
            following = result[(index + 1) % count]
            angle = _turn_deviation_degrees(previous, vertex, following)
            error = _point_segment_distance(vertex.point, previous.point, following.point)
            if angle < threshold and error <= tolerance:
                removable.append((error, angle, index))
        if not removable:
            break
        _error, _angle, remove_index = min(removable)
        result.pop(remove_index)
    return result


def _nearest_bridge(parent: _Contour, child: _Contour) -> tuple[float, int, int]:
    """Find the shortest bridge after applying the game's ground projection."""
    best_distance = float("inf")
    best_parent = 0
    best_child = 0
    parent_ground = [project_vid_point_to_ground(vertex.point) for vertex in parent.vertices]
    child_ground = [project_vid_point_to_ground(vertex.point) for vertex in child.vertices]
    for parent_index, first in enumerate(parent_ground):
        for child_index, second in enumerate(child_ground):
            distance = math.dist(first, second)
            if distance < best_distance:
                best_distance = distance
                best_parent = parent_index
                best_child = child_index
    return best_distance, best_parent, best_child


def _build_bridge_tree(contours: list[_Contour]) -> tuple[int, list[dict[int, list[tuple[int, int]]]]]:
    """Build a deterministic minimum-spanning tree over all contour loops."""
    if not contours:
        return 0, []
    if len(contours) > 51:
        raise ValueError(
            f"Shadow silhouette contains {len(contours)} separate contour regions; "
            "more than 51 cannot fit the 255-point VID limit while preserving "
            "three points per contour and both directions of every bridge."
        )

    root = max(range(len(contours)), key=lambda index: contours[index].area2)
    connected = {root}
    children: list[dict[int, list[tuple[int, int]]]] = [dict() for _ in contours]

    while len(connected) < len(contours):
        best = None
        for parent_index in sorted(connected):
            for child_index in range(len(contours)):
                if child_index in connected:
                    continue
                distance, parent_vertex, child_vertex = _nearest_bridge(
                    contours[parent_index], contours[child_index]
                )
                candidate = (distance, parent_index, child_index, parent_vertex, child_vertex)
                if best is None or candidate < best:
                    best = candidate
        if best is None:
            raise RuntimeError("Could not connect all shadow contour regions")

        _distance, parent_index, child_index, parent_vertex, child_vertex = best
        parent_anchor = contours[parent_index].vertices[parent_vertex]
        child_anchor = contours[child_index].vertices[child_vertex]
        parent_anchor.protected = True
        child_anchor.protected = True
        children[parent_index].setdefault(parent_anchor.uid, []).append(
            (child_index, child_anchor.uid)
        )
        connected.add(child_index)

    for mapping in children:
        for parent_vertex in mapping:
            mapping[parent_vertex].sort(key=lambda item: item[0])
    return root, children


def _minimum_contour_counts(contours: list[_Contour]) -> list[int]:
    return [max(3, sum(1 for vertex in contour.vertices if vertex.protected))
            for contour in contours]


def _index_sample(vertices: list[_Vertex], target_count: int) -> list[_Vertex]:
    """Evenly sample one loop while retaining every protected vertex."""
    if target_count >= len(vertices):
        return vertices[:]
    protected = {index for index, vertex in enumerate(vertices) if vertex.protected}
    minimum = max(3, len(protected))
    target_count = max(minimum, min(len(vertices), int(target_count)))
    available = [index for index in range(len(vertices)) if index not in protected]

    def take_evenly(candidates: list[int], count: int) -> list[int]:
        if count <= 0 or not candidates:
            return []
        count = min(count, len(candidates))
        if count == len(candidates):
            return candidates[:]
        chosen = []
        used = set()
        for item in range(count):
            position = min(len(candidates) - 1,
                           int((item + 0.5) * len(candidates) / count))
            while position in used and position + 1 < len(candidates):
                position += 1
            used.add(position)
            chosen.append(candidates[position])
        return chosen

    selected = set(protected)
    selected.update(take_evenly(available, max(0, 3 - len(protected))))
    remaining = [index for index in available if index not in selected]
    selected.update(take_evenly(remaining, max(0, target_count - len(selected))))
    return [vertex for index, vertex in enumerate(vertices) if index in selected]


def _fit_contours_to_budget(contours: list[_Contour], max_points: int,
                            bridge_count: int) -> None:
    """Fit the 255-point budget, preserving all bridge anchors and loop closure."""
    contour_budget = max_points - 2 * bridge_count
    if sum(len(contour.vertices) for contour in contours) <= contour_budget:
        return

    minimums = _minimum_contour_counts(contours)
    minimum_total = sum(minimums)
    if minimum_total > contour_budget:
        raise ValueError(
            f"Shadow silhouette needs at least {minimum_total + 2 * bridge_count} points, "
            f"but a VID frame allows only {max_points}. Remove tiny separate regions "
            "or simplify the shadowcaster."
        )

    # First increase geometric tolerance. This keeps corners and meaningful Z
    # changes while removing progressively flatter segments.
    for tolerance in (4.5, 5.5, 7.0, 9.0, 12.0, 16.0):
        candidates = [
            _simplify_low_turn_vertices(
                _simplify_loop_3d(contour.vertices, tolerance),
                tolerance,
                MIN_TURN_DEGREES,
            )
            for contour in contours
        ]
        if sum(len(vertices) for vertices in candidates) <= contour_budget:
            for contour, vertices in zip(contours, candidates):
                contour.vertices = vertices
            return

    # Last resort: uniform index sampling. Protected bridge endpoints survive.
    working = [
        _simplify_low_turn_vertices(
            _simplify_loop_3d(contour.vertices, 16.0), 16.0, MIN_TURN_DEGREES
        )
        for contour in contours
    ]
    minimums = [max(3, sum(1 for vertex in vertices if vertex.protected))
                for vertices in working]
    minimum_total = sum(minimums)
    if minimum_total > contour_budget:
        raise ValueError("Protected VID shadow bridge endpoints exceed the 255-point limit")

    remaining_budget = contour_budget - minimum_total
    capacities = [max(0, len(vertices) - minimum)
                  for vertices, minimum in zip(working, minimums)]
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
        contour.vertices = _index_sample(working[index], minimums[index] + allocations[index])


def _build_bridged_path(contours: list[_Contour], root: int,
                        children: list[dict[int, list[tuple[int, int]]]]) -> list[tuple[int, int, int]]:
    """Walk every clockwise loop and traverse each zero-width bridge both ways."""
    path: list[tuple[int, int, int]] = []
    loop_index_by_uid = [
        {vertex.uid: index for index, vertex in enumerate(contour.vertices)}
        for contour in contours
    ]

    def visit_children(loop_id: int, current_index: int) -> None:
        current = contours[loop_id].vertices[current_index]
        for child_id, child_anchor_uid in children[loop_id].get(current.uid, ()):
            child_index = loop_index_by_uid[child_id].get(child_anchor_uid)
            if child_index is None:
                raise RuntimeError("A protected shadow bridge endpoint was removed")
            child_anchor = contours[child_id].vertices[child_index]
            path.append(child_anchor.point)
            walk_loop(child_id, child_index, is_root=False)
            path.append(current.point)

    def walk_loop(loop_id: int, start_index: int, *, is_root: bool) -> None:
        vertices = contours[loop_id].vertices
        count = len(vertices)
        if is_root:
            path.append(vertices[start_index].point)
        visit_children(loop_id, start_index)
        for step in range(1, count):
            index = (start_index + step) % count
            path.append(vertices[index].point)
            visit_children(loop_id, index)
        if not is_root:
            path.append(vertices[start_index].point)

    walk_loop(root, 0, is_root=True)
    return path


def build_shadow_points(
    width: int,
    height: int,
    rgba: bytes | bytearray,
    z_words: bytes | bytearray,
    *,
    alpha_threshold: int = ALPHA_THRESHOLD,
    max_points: int = MAX_SHADOW_POINTS,
    min_turn_degrees: float = MIN_TURN_DEGREES,
    small_hole_area: int = SMALL_HOLE_AREA,
    outline_sample_step: int = OUTLINE_SAMPLE_STEP,
    line_tolerance: float = SHADOW_LINE_TOLERANCE,
) -> list[tuple[int, int, int]]:
    """Generate sparse clockwise 3D outlines from visible pixels with valid Position samples.

    Coordinates in the VID are (x, row + z, z), matching the game's own
    converter and its ground projection. Every third outline pixel is sampled
    before a 3D Ramer-Douglas-Peucker pass with a 3.5-pixel tolerance removes
    raster stair-steps and near-straight vertices. Disconnected regions and sizeable holes retain separate contours;
    zero-width bridges connect them in both directions. Small holes up to eight
    pixels are filled. A frame never contains more than 255 signed WORD triplets.
    """
    width, height = int(width), int(height)
    if width <= 0 or height <= 0:
        raise ValueError("Shadow point dimensions must be positive")
    pixel_count = width * height
    if len(rgba) < pixel_count * 4:
        raise ValueError("RGBA frame is too short for shadow point generation")
    if len(z_words) < pixel_count * 2:
        raise ValueError("Position frame is too short for shadow point generation")

    max_points = max(3, min(MAX_SHADOW_POINTS, int(max_points)))
    outline_sample_step = max(1, int(outline_sample_step))
    line_tolerance = max(0.0, float(line_tolerance))
    alpha_threshold = max(0, min(255, int(alpha_threshold)))

    visible = bytearray(pixel_count)
    for index in range(pixel_count):
        if int(rgba[index * 4 + 3]) <= alpha_threshold:
            continue
        # Zero is reserved for an invalid shadow sample. The Position pass
        # packs the lowest representable height (-128) as WORD 1, so a valid
        # sample at that limit is not confused with the background sentinel.
        if _read_u16(z_words, index) > 0:
            visible[index] = 1
    if not any(visible):
        return []

    # Preserve the original render-backed mask. Hole filling is only a
    # topological cleanup operation; newly filled background pixels do not have
    # a real Position sample and must never be used as contour vertices.
    source_visible = visible[:]
    _fill_small_holes(visible, width, height, max_area=small_hole_area)
    traced = _trace_boundary_loops(visible, width, height)
    if not traced:
        return []

    contours: list[_Contour] = []
    next_uid = 0
    for boundary_pixels, area2 in traced:
        raw_vertices = []
        for x, y, pixel_index in boundary_pixels:
            # The traced mask may contain pixels that were synthesized by the
            # small-hole cleanup. Only samples present in the original
            # Alpha+Position intersection are allowed to contribute Z.
            if not source_visible[pixel_index]:
                continue
            word = _read_u16(z_words, pixel_index)
            if word <= 0:
                continue
            z = _z_from_word(word)
            if not isinstance(z, int):
                continue
            raw_vertices.append(
                _Vertex(
                    x=x,
                    y=y,
                    z=z,
                    uid=next_uid + len(raw_vertices),
                )
            )
        next_uid += len(raw_vertices)
        sampled = _sample_outline(raw_vertices, outline_sample_step)
        simplified = _simplify_loop_3d(sampled, line_tolerance)
        simplified = _simplify_low_turn_vertices(
            simplified, line_tolerance, min_turn_degrees
        )
        # Tiny specks that cannot make a closed contour are not useful shadow
        # volumes, so they are excluded rather than bridged as degenerate loops.
        if len(simplified) >= 3:
            contours.append(_Contour(vertices=simplified, area2=int(area2)))

    if not contours:
        return []

    root, children = _build_bridge_tree(contours)
    _fit_contours_to_budget(contours, max_points, max(0, len(contours) - 1))
    points = _build_bridged_path(contours, root, children)
    if len(points) > max_points:
        raise RuntimeError(
            f"Shadow-point optimizer produced {len(points)} points; maximum is {max_points}"
        )
    for point in points:
        if any(value < -32768 or value > 32767 for value in point):
            raise ValueError("Shadow point coordinates must fit signed 16-bit values")
    return points
