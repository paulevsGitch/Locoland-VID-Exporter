# SPDX-License-Identifier: MIT
"""Extract game-compatible VID shadow outlines from evaluated scene geometry."""
from __future__ import annotations

import math

from . import shadow_points as _alpha


MAX_SHADOW_POINTS = 255
# Warn before the expensive edge-classification phase. These limits are
# advisory only: Shadow Volume continues with the full evaluated geometry.
SHADOW_VOLUME_WARNING_VERTICES = 100_000
SHADOW_VOLUME_WARNING_FACES = 50_000
SHADOW_VOLUME_WARNING_INSTANCES = 500
# The game light points from the ground back toward the source point.
GROUND_PROJECTION_X = _alpha.GROUND_PROJECTION_X
GROUND_PROJECTION_Y = _alpha.GROUND_PROJECTION_Y
GAME_LIGHT_DIRECTION = (-GROUND_PROJECTION_X, -GROUND_PROJECTION_Y, 1.0)
GEOMETRY_SIMPLIFY_TOLERANCE = 0.75
SHADOW_VOLUME_MAX_VERTICES = 250_000
SHADOW_VOLUME_MAX_FACES = 200_000
SHADOW_VOLUME_MAX_INSTANCES = 2_500
MAX_BRIDGE_VALIDATION_ATTEMPTS = 20_000
MAX_BRIDGE_INTERSECTION_TESTS = 2_000_000
MAX_SELF_INTERSECTION_TESTS = 2_000_000
MAX_CONTOUR_VERTICES = 2_048
MAX_EXTRACTED_SILHOUETTE_LOOPS = 2_048
MAX_EXTRACTED_SILHOUETTE_EDGES = 500_000
_NORMAL_EPSILON = 1.0e-9


def _dot(a, b):
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _sub(a, b):
    return a[0] - b[0], a[1] - b[1], a[2] - b[2]


def _cross(a, b):
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def _normalize(vector):
    length = math.sqrt(_dot(vector, vector))
    if length <= _NORMAL_EPSILON:
        return None
    return tuple(value / length for value in vector)


def _polygon_normal(vertices, face):
    """Compute a stable Newell normal from world-space polygon vertices."""
    if len(face) < 3:
        return None
    nx = ny = nz = 0.0
    for index, vertex_index in enumerate(face):
        current = vertices[vertex_index]
        following = vertices[face[(index + 1) % len(face)]]
        nx += (current[1] - following[1]) * (current[2] + following[2])
        ny += (current[2] - following[2]) * (current[0] + following[0])
        nz += (current[0] - following[0]) * (current[1] + following[1])
    return _normalize((nx, ny, nz))


def _orient_faces_consistently(faces):
    """Repair inconsistent winding across manifold edges in each face component."""
    normalized = [tuple(int(index) for index in face) for face in faces]
    edge_uses = {}
    for face_index, face in enumerate(normalized):
        if len(face) < 3:
            continue
        for index, first in enumerate(face):
            second = face[(index + 1) % len(face)]
            if first == second:
                continue
            edge = (first, second) if first < second else (second, first)
            direction = 1 if first < second else -1
            edge_uses.setdefault(edge, []).append((face_index, direction))

    adjacency = [[] for _ in normalized]
    for uses in edge_uses.values():
        if len(uses) != 2:
            continue
        (first_face, first_direction), (second_face, second_direction) = uses
        relation = -first_direction * second_direction
        adjacency[first_face].append((second_face, relation))
        adjacency[second_face].append((first_face, relation))

    flips = {}
    for seed in range(len(normalized)):
        if seed in flips or len(normalized[seed]) < 3:
            continue
        flips[seed] = 1
        pending = [seed]
        component = []
        consistent = True
        while pending:
            face_index = pending.pop()
            component.append(face_index)
            for neighbour, relation in adjacency[face_index]:
                expected = flips[face_index] * relation
                if neighbour in flips:
                    if flips[neighbour] != expected:
                        consistent = False
                    continue
                flips[neighbour] = expected
                pending.append(neighbour)
        if not consistent:
            for face_index in component:
                flips[face_index] = 1

    return [
        tuple(reversed(face)) if flips.get(index, 1) < 0 else face
        for index, face in enumerate(normalized)
    ]


def extract_silhouette_loops(vertices, faces, light_direction=GAME_LIGHT_DIRECTION):
    """Return closed vertex-index loops from front/back-facing edge boundaries.

    The contour graph is intentionally undirected. At a branching vertex, the
    continuation follows the straightest 3D direction, preserving the original
    surface outline instead of imposing face-winding direction on non-manifold
    or high-valence topology.
    """
    light = _normalize(tuple(float(value) for value in light_direction))
    if light is None:
        raise ValueError("Shadow Volume light direction must be non-zero")

    edge_faces = {}
    for face in _orient_faces_consistently(faces):
        face = tuple(int(index) for index in face)
        if len(face) < 3:
            continue
        normal = _polygon_normal(vertices, face)
        if normal is None:
            continue
        faces_light = _dot(normal, light) > 0.0
        for index, first in enumerate(face):
            second = face[(index + 1) % len(face)]
            if first == second:
                continue
            edge = (first, second) if first < second else (second, first)
            edge_faces.setdefault(edge, []).append(faces_light)

    silhouette_edges = []
    for edge, adjacent in edge_faces.items():
        if len(adjacent) == 1:
            selected = bool(adjacent[0])
        else:
            selected = any(adjacent) and not all(adjacent)
        if selected:
            silhouette_edges.append(edge)

    if not silhouette_edges:
        return []
    if len(silhouette_edges) > MAX_EXTRACTED_SILHOUETTE_EDGES:
        raise RuntimeError(
            "Shadow Volume stopped because the mesh produced "
            f"{len(silhouette_edges):,} silhouette edges; the safety limit is "
            f"{MAX_EXTRACTED_SILHOUETTE_EDGES:,}. Simplify the Shadowcaster or "
            "use Alpha-Based mode."
        )

    adjacency = {}
    for edge_id, (first, second) in enumerate(silhouette_edges):
        adjacency.setdefault(first, []).append((second, edge_id))
        adjacency.setdefault(second, []).append((first, edge_id))

    unused = bytearray(b"\x01") * len(silhouette_edges)
    remaining_edges = len(silhouette_edges)
    next_start_edge = 0
    loops = []

    while remaining_edges > 0:
        while next_start_edge < len(unused) and not unused[next_start_edge]:
            next_start_edge += 1
        if next_start_edge >= len(unused):
            break

        start_edge_id = next_start_edge
        edges_before_walk = remaining_edges
        first, second = silhouette_edges[start_edge_id]
        start = min(
            (vertex for vertex in (first, second)
             if len(adjacency.get(vertex, ())) != 2),
            default=min(first, second),
        )
        current = start
        previous = None
        path = [start]
        path_vertices = {start}
        closed = False

        for _step in range(len(silhouette_edges) + 1):
            candidates = [
                (neighbor, edge_id)
                for neighbor, edge_id in adjacency.get(current, ())
                if unused[edge_id]
            ]
            if not candidates:
                break

            if previous is None or len(candidates) == 1:
                next_vertex, edge_id = min(candidates, key=lambda item: (item[0], item[1]))
            else:
                incoming = _normalize(_sub(vertices[current], vertices[previous]))

                def continuation_score(item):
                    neighbor, candidate_edge = item
                    outgoing_direction = _normalize(_sub(vertices[neighbor], vertices[current]))
                    score = (
                        _dot(incoming, outgoing_direction)
                        if incoming is not None and outgoing_direction is not None
                        else -2.0
                    )
                    return score, -neighbor, -candidate_edge

                next_vertex, edge_id = max(candidates, key=continuation_score)

            unused[edge_id] = 0
            remaining_edges -= 1
            if next_vertex == start:
                closed = len(path) >= 3
                break
            if next_vertex in path_vertices:
                break
            path.append(next_vertex)
            path_vertices.add(next_vertex)
            previous, current = current, next_vertex

        if closed:
            loops.append(path)
            if len(loops) > MAX_EXTRACTED_SILHOUETTE_LOOPS:
                raise RuntimeError(
                    "Shadow Volume stopped because the mesh produced more than "
                    f"{MAX_EXTRACTED_SILHOUETTE_LOOPS:,} separate silhouette loops. "
                    "Simplify the Shadowcaster or use Alpha-Based mode."
                )
        if remaining_edges == edges_before_walk:
            unused[start_edge_id] = 0
            remaining_edges -= 1

    return loops

def _ground_xy(vertex):
    """Return the OpenLocoland ground projection of one VID outline point."""
    return _alpha.project_vid_point_to_ground(vertex.point)


def _orientation(a, b, c):
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def _on_segment(point, first, second, epsilon=1.0e-8):
    return (
        min(first[0], second[0]) - epsilon <= point[0] <= max(first[0], second[0]) + epsilon
        and min(first[1], second[1]) - epsilon <= point[1] <= max(first[1], second[1]) + epsilon
        and abs(_orientation(first, second, point)) <= epsilon
    )


def _segments_intersect(a, b, c, d, epsilon=1.0e-8):
    o1 = _orientation(a, b, c)
    o2 = _orientation(a, b, d)
    o3 = _orientation(c, d, a)
    o4 = _orientation(c, d, b)
    if ((o1 > epsilon and o2 < -epsilon) or (o1 < -epsilon and o2 > epsilon)) and (
        (o3 > epsilon and o4 < -epsilon) or (o3 < -epsilon and o4 > epsilon)
    ):
        return True
    return (
        (abs(o1) <= epsilon and _on_segment(c, a, b, epsilon))
        or (abs(o2) <= epsilon and _on_segment(d, a, b, epsilon))
        or (abs(o3) <= epsilon and _on_segment(a, c, d, epsilon))
        or (abs(o4) <= epsilon and _on_segment(b, c, d, epsilon))
    )


def _loop_self_intersects(vertices):
    """Detect contour crossings using a bounded sweep over edge bounding boxes."""
    projected = [_ground_xy(vertex) for vertex in vertices]
    count = len(projected)
    if count < 4:
        return False

    segments = []
    for index in range(count):
        first = projected[index]
        second = projected[(index + 1) % count]
        segments.append((
            min(first[0], second[0]), max(first[0], second[0]),
            min(first[1], second[1]), max(first[1], second[1]),
            index, first, second,
        ))
    segments.sort(key=lambda item: (item[0], item[2], item[1], item[4]))

    active = []
    tests = 0
    for current in segments:
        min_x, _max_x, min_y, max_y, current_index, a, b = current
        active = [segment for segment in active if segment[1] >= min_x - 1.0e-8]
        for candidate in active:
            _candidate_min_x, candidate_max_x, candidate_min_y, candidate_max_y, candidate_index, c, d = candidate
            if candidate_max_y < min_y - 1.0e-8 or max_y < candidate_min_y - 1.0e-8:
                continue
            if candidate_index in {
                current_index,
                (current_index - 1) % count,
                (current_index + 1) % count,
            }:
                continue
            tests += 1
            if tests > MAX_SELF_INTERSECTION_TESTS:
                raise RuntimeError(
                    "Shadow Volume could not validate a highly detailed contour within "
                    f"{MAX_SELF_INTERSECTION_TESTS:,} segment checks. Simplify the "
                    "Shadowcaster or use Alpha-Based mode."
                )
            if _segments_intersect(a, b, c, d):
                return True
        active.append(current)
    return False

def _loop_area2(vertices):
    projected = [_ground_xy(vertex) for vertex in vertices]
    area = 0.0
    for index, (x1, y1) in enumerate(projected):
        x2, y2 = projected[(index + 1) % len(projected)]
        area += x1 * y2 - x2 * y1
    return int(round(area * 1000.0))


def _safe_bridge_clear(first, second, contours, bridges, edge_check_budget):
    """Reject bridge segments that cross contour edges or earlier bridges."""
    a = _ground_xy(first)
    b = _ground_xy(second)
    bridge_min_x, bridge_max_x = sorted((a[0], b[0]))
    bridge_min_y, bridge_max_y = sorted((a[1], b[1]))

    for contour in contours:
        loop = contour.vertices
        for index, vertex in enumerate(loop):
            following = loop[(index + 1) % len(loop)]
            c = _ground_xy(vertex)
            d = _ground_xy(following)
            if c == a or d == a or c == b or d == b:
                continue
            if max(c[0], d[0]) < bridge_min_x - 1.0e-8:
                continue
            if min(c[0], d[0]) > bridge_max_x + 1.0e-8:
                continue
            if max(c[1], d[1]) < bridge_min_y - 1.0e-8:
                continue
            if min(c[1], d[1]) > bridge_max_y + 1.0e-8:
                continue
            edge_check_budget[0] += 1
            if edge_check_budget[0] > MAX_BRIDGE_INTERSECTION_TESTS:
                raise RuntimeError(
                    "Shadow Volume stopped bridge validation after reaching its "
                    f"{MAX_BRIDGE_INTERSECTION_TESTS:,} intersection-test safety budget. "
                    "Simplify the Shadowcaster or use Alpha-Based mode."
                )
            if _segments_intersect(a, b, c, d):
                return False

    for old_a, old_b in bridges:
        c, d = _ground_xy(old_a), _ground_xy(old_b)
        if a in (c, d) or b in (c, d):
            continue
        if max(c[0], d[0]) < bridge_min_x - 1.0e-8:
            continue
        if min(c[0], d[0]) > bridge_max_x + 1.0e-8:
            continue
        if max(c[1], d[1]) < bridge_min_y - 1.0e-8:
            continue
        if min(c[1], d[1]) > bridge_max_y + 1.0e-8:
            continue
        edge_check_budget[0] += 1
        if edge_check_budget[0] > MAX_BRIDGE_INTERSECTION_TESTS:
            raise RuntimeError(
                "Shadow Volume stopped bridge validation after reaching its "
                f"{MAX_BRIDGE_INTERSECTION_TESTS:,} intersection-test safety budget. "
                "Simplify the Shadowcaster or use Alpha-Based mode."
            )
        if _segments_intersect(a, b, c, d):
            return False
    return True


def _build_safe_bridge_tree(contours, edge_check_budget=None):
    """Build a deterministic minimum spanning tree in ground-projection space."""
    if not contours:
        return 0, []
    if len(contours) > 51:
        raise ValueError(
            f"Shadow Volume found {len(contours)} separate silhouette loops; "
            "more than 51 cannot fit the 255-point VID limit with closed loops and bridges."
        )

    root = max(range(len(contours)), key=lambda index: contours[index].area2)
    connected = {root}
    children = [dict() for _ in contours]
    bridges = []
    projected = [
        [(vertex, _ground_xy(vertex)) for vertex in contour.vertices]
        for contour in contours
    ]
    edge_check_budget = edge_check_budget if edge_check_budget is not None else [0]
    validation_attempts = 0

    while len(connected) < len(contours):
        unconnected = set(range(len(contours))) - connected
        candidates = []
        for parent_index in sorted(connected):
            for child_index in sorted(unconnected):
                for parent_vertex, parent_xy in projected[parent_index]:
                    for child_vertex, child_xy in projected[child_index]:
                        distance = math.hypot(
                            parent_xy[0] - child_xy[0],
                            parent_xy[1] - child_xy[1],
                        )
                        candidates.append((
                            distance, parent_index, child_index,
                            parent_vertex.uid, child_vertex.uid,
                            parent_vertex, child_vertex,
                        ))
        candidates.sort(key=lambda item: item[:5])

        selected = None
        for candidate in candidates:
            validation_attempts += 1
            if validation_attempts > MAX_BRIDGE_VALIDATION_ATTEMPTS:
                raise RuntimeError(
                    "Shadow Volume stopped bridge search after reaching its "
                    f"{MAX_BRIDGE_VALIDATION_ATTEMPTS:,}-candidate safety budget. "
                    "Simplify the Shadowcaster or use Alpha-Based mode."
                )
            _distance, _parent_index, _child_index, _parent_uid, _child_uid, parent_vertex, child_vertex = candidate
            if _safe_bridge_clear(
                parent_vertex, child_vertex, contours, bridges, edge_check_budget
            ):
                selected = candidate
                break

        if selected is None:
            raise RuntimeError(
                "Shadow Volume contours cannot be connected without crossing a contour. "
                "Check mesh winding/topology or use Alpha-Based mode."
            )

        _distance, parent_index, child_index, parent_uid, child_uid, parent_vertex, child_vertex = selected
        parent_vertex.protected = True
        child_vertex.protected = True
        children[parent_index].setdefault(parent_uid, []).append((child_index, child_uid))
        bridges.append((parent_vertex, child_vertex))
        connected.add(child_index)

    for mapping in children:
        for anchor_uid in mapping:
            mapping[anchor_uid].sort(key=lambda item: item[0])
    return root, children

def _reduce_contour_vertices(vertices, warning_callback=None):
    """Reduce dense loops with topology-aware 3D simplification before sampling."""
    simplified = _alpha._simplify_loop_3d(vertices, GEOMETRY_SIMPLIFY_TOLERANCE)
    if len(simplified) < 3:
        return []
    if len(simplified) > MAX_CONTOUR_VERTICES:
        for tolerance in (1.5, 2.5, 4.0, 6.0, 9.0, 13.0, 18.0):
            candidate = _alpha._simplify_loop_3d(vertices, tolerance)
            candidate = _alpha._simplify_low_turn_vertices(
                candidate, tolerance, _alpha.MIN_TURN_DEGREES
            )
            if len(candidate) >= 3:
                simplified = candidate
            if len(simplified) <= MAX_CONTOUR_VERTICES:
                break
    if len(simplified) > MAX_CONTOUR_VERTICES:
        simplified = _sample_contour_vertices(simplified, MAX_CONTOUR_VERTICES)
        if warning_callback is not None:
            warning_callback(
                "Shadow Volume sampled an exceptionally dense silhouette contour "
                f"to {MAX_CONTOUR_VERTICES} ordered points after geometric simplification."
            )
    simplified = _alpha._simplify_low_turn_vertices(
        simplified, GEOMETRY_SIMPLIFY_TOLERANCE, _alpha.MIN_TURN_DEGREES
    )
    return simplified if len(simplified) >= 3 else []


def _sample_contour_vertices(vertices, maximum):
    """Uniformly sample an ordered contour while retaining its extrema."""
    count = len(vertices)
    maximum = max(3, int(maximum))
    if count <= maximum:
        return vertices[:]
    indices = {
        int(round(index * (count - 1) / float(maximum - 1)))
        for index in range(maximum)
    }
    for attribute in ("x", "y", "z"):
        indices.add(min(range(count), key=lambda index: getattr(vertices[index], attribute)))
        indices.add(max(range(count), key=lambda index: getattr(vertices[index], attribute)))
    return [vertices[index] for index in sorted(indices)]


def build_shadow_points_from_geometry(
    mesh_sources, projector, *, max_points=MAX_SHADOW_POINTS, warning_callback=None
):
    """Build VID shadow points from evaluated mesh geometry with a bounded bridge search."""
    total_vertices = sum(len(vertices) for vertices, _faces in mesh_sources)
    total_faces = sum(len(faces) for _vertices, faces in mesh_sources)
    if total_vertices > SHADOW_VOLUME_MAX_VERTICES or total_faces > SHADOW_VOLUME_MAX_FACES:
        raise RuntimeError(
            "Shadow Volume stopped at its geometry safety limit "
            f"({total_vertices:,} vertices, {total_faces:,} faces). "
            "Simplify the Shadowcaster or use Alpha-Based mode."
        )

    max_points = max(3, min(MAX_SHADOW_POINTS, int(max_points)))
    maximum_loop_count = max(1, (max_points + 2) // 5)
    contours = []
    next_uid = 0

    for world_vertices, faces in mesh_sources:
        if not world_vertices or not faces:
            continue
        projected_pixels = [projector(point) for point in world_vertices]
        if any(point is None for point in projected_pixels):
            continue
        vid_vertices = [
            (float(point[0]), float(point[1]) + float(point[2]), float(point[2]))
            for point in projected_pixels
        ]

        for loop in extract_silhouette_loops(vid_vertices, faces):
            vertices = []
            for vertex_index in loop:
                projected = projected_pixels[vertex_index]
                x = int(round(float(projected[0])))
                row = int(round(float(projected[1])))
                z = int(math.floor(float(projected[2]) + 1.0e-7))
                vertex = _alpha._Vertex(x=x, y=row, z=z, uid=next_uid)
                next_uid += 1
                if not vertices or vertex.point != vertices[-1].point:
                    vertices.append(vertex)
            if len(vertices) > 1 and vertices[0].point == vertices[-1].point:
                vertices.pop()
            if len(vertices) < 3:
                continue

            area2 = _loop_area2(vertices)
            if area2 == 0:
                continue
            if area2 < 0:
                vertices.reverse()
                area2 = -area2

            simplified = _reduce_contour_vertices(vertices, warning_callback)
            if len(simplified) < 3:
                continue
            if _loop_self_intersects(simplified):
                repaired = None
                for tolerance in (1.0, 1.5, 2.5, 4.0, 6.0, 9.0, 13.0, 18.0, 24.0, 32.0, 48.0):
                    candidate = _alpha._simplify_loop_3d(vertices, tolerance)
                    candidate = _alpha._simplify_low_turn_vertices(
                        candidate, tolerance, _alpha.MIN_TURN_DEGREES
                    )
                    if len(candidate) >= 3 and not _loop_self_intersects(candidate):
                        repaired = candidate
                        if warning_callback is not None:
                            warning_callback(
                                "Shadow Volume increased contour simplification to "
                                f"{tolerance:g} pixels to remove a ground-projection crossing."
                            )
                        break
                if repaired is None:
                    raise RuntimeError(
                        "Shadow Volume produced a self-intersecting ground projection "
                        "that could not be simplified without changing its topology. "
                        "Check mesh winding/topology or use Alpha-Based mode."
                    )
                simplified = repaired
            simplified_area2 = _loop_area2(simplified)
            if simplified_area2 == 0:
                continue
            if simplified_area2 < 0:
                simplified.reverse()
                simplified_area2 = -simplified_area2
            contours.append(_alpha._Contour(simplified, simplified_area2))

    if not contours:
        return []

    initial_count = len(contours)
    contours.sort(key=lambda contour: (
        int(contour.area2),
        len(contour.vertices),
        -min((vertex.uid for vertex in contour.vertices), default=0),
    ), reverse=True)
    if len(contours) > maximum_loop_count:
        contours = contours[:maximum_loop_count]
        if warning_callback is not None:
            warning_callback(
                f"Shadow Volume retained the {maximum_loop_count} largest projected "
                f"silhouette loops out of {initial_count}; omitted "
                f"{initial_count - maximum_loop_count} smaller isolated components "
                f"to fit the {max_points}-point VID limit."
            )

    bridge_count = max(0, len(contours) - 1)
    # Reduce contours before bridge search so exact nearest-bridge validation
    # remains bounded by the 255-point output budget, even for dense meshes.
    _alpha._fit_contours_to_budget(contours, max_points, bridge_count)
    edge_check_budget = [0]
    root, children = _build_safe_bridge_tree(contours, edge_check_budget=edge_check_budget)
    _alpha._fit_contours_to_budget(contours, max_points, bridge_count)
    points = _alpha._build_bridged_path(contours, root, children)
    if len(points) > max_points:
        raise RuntimeError(
            f"Shadow Volume optimizer produced {len(points)} points; maximum is {max_points}"
        )
    for point in points:
        if any(value < -32768 or value > 32767 for value in point):
            raise ValueError("Shadow Volume coordinates must fit signed 16-bit values")
    return points

def build_shadow_points_from_scene(
    context, width, height, export_objects=None, *, warning_callback=None
):
    """Extract a game-light silhouette from evaluated Blender scene geometry.

    If ``export_objects`` is supplied, those objects are treated as an explicit
    source scope even when they are temporarily hidden from the colour render
    (as happens for a selected Shadowcaster). Dependency-graph instances whose
    instancer belongs to that scope are included as well.
    """
    import bpy
    from bpy_extras.object_utils import world_to_camera_view
    from mathutils import Vector

    scene = context.scene
    camera = scene.camera
    if camera is None:
        raise RuntimeError("Shadow Volume mode requires the Locoland export camera")
    if getattr(camera.data, "type", None) != "ORTHO":
        raise RuntimeError("Shadow Volume mode requires an orthographic export camera")

    from ..render.depth_capture import _camera_world_z_to_screen_scale
    pixels_per_world_z = _camera_world_z_to_screen_scale(scene, camera, int(height))

    if export_objects is None:
        from ..scene_setup import exportable_objects
        export_objects = exportable_objects(context, selected_only=False)
    target_ids = {obj.as_pointer() for obj in export_objects if obj is not None}
    scene_object_ids = {obj.as_pointer() for obj in scene.objects}

    depsgraph = context.evaluated_depsgraph_get()
    mesh_sources = []
    allowed_types = {"MESH", "CURVE", "SURFACE", "FONT", "META"}
    seen_instances = set()
    total_vertices = 0
    total_faces = 0
    warning_sent = False

    def emit_complexity_warning():
        nonlocal warning_sent
        if warning_sent:
            return
        if (
            total_vertices >= SHADOW_VOLUME_WARNING_VERTICES
            or total_faces >= SHADOW_VOLUME_WARNING_FACES
            or len(seen_instances) >= SHADOW_VOLUME_WARNING_INSTANCES
        ):
            warning_sent = True
            warning = (
                "Shadow Volume is processing heavy evaluated geometry: at least "
                f"{total_vertices:,} vertices, {total_faces:,} faces across "
                f"{len(seen_instances):,} mesh instances. Export will continue. "
                "For faster exports, assign a simplified Shadowcaster object."
            )
            if warning_callback is not None:
                warning_callback(warning)

    for instance in depsgraph.object_instances:
        evaluated_obj = getattr(instance, "object", None)
        if evaluated_obj is None or getattr(evaluated_obj, "type", None) not in allowed_types:
            continue
        original = getattr(evaluated_obj, "original", evaluated_obj)
        parent_eval = getattr(instance, "parent", None)
        parent_original = getattr(parent_eval, "original", parent_eval) if parent_eval else None
        is_instance = bool(getattr(instance, "is_instance", False))
        try:
            original_id = original.as_pointer()
            parent_id = parent_original.as_pointer() if parent_original is not None else None
            explicitly_in_scope = original_id in target_ids or parent_id in target_ids
            # The chosen Shadowcaster is hidden from the regular colour render,
            # but must remain a valid geometry source for this extraction pass.
            if bool(getattr(original, "hide_render", False)) and not explicitly_in_scope:
                continue
        except ReferenceError:
            continue

        include = original_id in target_ids
        if is_instance:
            include = include or parent_id in target_ids
            if not include and original_id not in scene_object_ids:
                include = parent_original is not None and not bool(
                    getattr(parent_original, "hide_render", False)
                )
        if not include:
            continue

        persistent_id = tuple(getattr(instance, "persistent_id", ()) or ())
        instance_key = (original_id, persistent_id, tuple(round(v, 7) for row in instance.matrix_world for v in row))
        if instance_key in seen_instances:
            continue
        seen_instances.add(instance_key)
        if len(seen_instances) > SHADOW_VOLUME_MAX_INSTANCES:
            raise RuntimeError(
                "Shadow Volume stopped at its evaluated-instance safety limit "
                f"({len(seen_instances):,} instances). Simplify the Shadowcaster "
                "or use Alpha-Based mode."
            )

        mesh = None
        try:
            try:
                mesh = evaluated_obj.to_mesh(
                    preserve_all_data_layers=True, depsgraph=depsgraph
                )
            except TypeError:
                mesh = evaluated_obj.to_mesh()
            if mesh is None or not getattr(mesh, "polygons", None):
                continue

            total_vertices += len(mesh.vertices)
            total_faces += len(mesh.polygons)
            if total_vertices > SHADOW_VOLUME_MAX_VERTICES or total_faces > SHADOW_VOLUME_MAX_FACES:
                raise RuntimeError(
                    "Shadow Volume stopped at its geometry safety limit "
                    f"({total_vertices:,} vertices, {total_faces:,} faces). "
                    "Simplify the Shadowcaster or use Alpha-Based mode."
                )
            emit_complexity_warning()

            matrix_world = instance.matrix_world
            vertices = []
            for vertex in mesh.vertices:
                point = matrix_world @ vertex.co
                vertices.append((float(point.x), float(point.y), float(point.z)))
            faces = [tuple(int(index) for index in polygon.vertices)
                     for polygon in mesh.polygons if len(polygon.vertices) >= 3]
            if vertices and faces:
                mesh_sources.append((vertices, faces))
        finally:
            if mesh is not None:
                try:
                    evaluated_obj.to_mesh_clear()
                except Exception:
                    pass

    if not mesh_sources:
        raise RuntimeError(
            "Shadow Volume could not find evaluated mesh geometry in the export scope. "
            "Check the model collection, Shadowcaster hierarchy and Geometry Nodes instances."
        )

    # A final check also covers many small instances that collectively exceed
    # the warning threshold, even if no individual evaluated mesh was large.
    total_vertices = sum(len(vertices) for vertices, _faces in mesh_sources)
    total_faces = sum(len(faces) for _vertices, faces in mesh_sources)
    if not warning_sent and (
        total_vertices >= SHADOW_VOLUME_WARNING_VERTICES
        or total_faces >= SHADOW_VOLUME_WARNING_FACES
        or len(mesh_sources) >= SHADOW_VOLUME_WARNING_INSTANCES
    ):
        warning = (
            "Shadow Volume is processing heavy evaluated geometry: "
            f"{total_vertices:,} vertices, {total_faces:,} faces across "
            f"{len(mesh_sources):,} mesh instances. Export will continue. "
            "For faster exports, assign a simplified Shadowcaster object."
        )
        if warning_callback is not None:
            warning_callback(warning)

    def project_world_point(world_point):
        point = world_to_camera_view(scene, camera, Vector(world_point))
        if not all(math.isfinite(float(value)) for value in (point.x, point.y, point.z)):
            return None
        x = float(point.x) * int(width)
        row = (1.0 - float(point.y)) * int(height)
        projected_z = float(world_point[2]) * pixels_per_world_z
        return x, row, projected_z

    points = build_shadow_points_from_geometry(
        mesh_sources, project_world_point, warning_callback=warning_callback
    )
    if not points:
        raise RuntimeError(
            "Shadow Volume did not produce a closed silhouette. Check mesh normals and topology, "
            "or use Alpha-Based mode for open/transparent geometry."
        )
    return points
