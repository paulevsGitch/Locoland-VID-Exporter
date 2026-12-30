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
# Reverse of the game's ground-projection ray (0.35, -0.7, -1).
GAME_LIGHT_DIRECTION = (-0.35, 0.70, 1.0)
GROUND_PROJECTION_X = 0.35
GROUND_PROJECTION_Y = 0.30
GEOMETRY_SIMPLIFY_TOLERANCE = 0.75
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


def extract_silhouette_loops(vertices, faces, light_direction=GAME_LIGHT_DIRECTION):
    """Return closed vertex-index loops from front/back-facing edge boundaries.

    ``vertices`` must contain VID-space XYZ triples (``x``, ``row + z``, ``z``)
    and ``faces`` polygon index sequences with consistent winding. Open boundary edges are retained
    when their only face faces the game light. Non-manifold edges are retained
    only when their adjacent faces include both facing classifications.
    """
    light = _normalize(tuple(float(value) for value in light_direction))
    if light is None:
        raise ValueError("Shadow Volume light direction must be non-zero")

    edge_faces = {}
    for face in faces:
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

    adjacency = {}
    for edge_id, (first, second) in enumerate(silhouette_edges):
        adjacency.setdefault(first, []).append((second, edge_id))
        adjacency.setdefault(second, []).append((first, edge_id))

    unused = set(range(len(silhouette_edges)))
    loops = []
    while unused:
        start_edge_id = min(unused)
        first, second = silhouette_edges[start_edge_id]
        endpoints = [first, second]
        start = min(
            (vertex for vertex in endpoints if len(adjacency.get(vertex, ())) != 2),
            default=min(endpoints),
        )
        current = start
        previous = None
        path = [start]
        closed = False

        for _step in range(len(silhouette_edges) + 1):
            candidates = [
                (neighbor, edge_id)
                for neighbor, edge_id in adjacency.get(current, ())
                if edge_id in unused
            ]
            if not candidates:
                break

            if previous is None or len(candidates) == 1:
                next_vertex, edge_id = min(candidates, key=lambda item: (item[0], item[1]))
            else:
                incoming = _normalize(_sub(vertices[current], vertices[previous]))

                def continuation_score(item):
                    neighbor, candidate_edge = item
                    outgoing = _normalize(_sub(vertices[neighbor], vertices[current]))
                    score = _dot(incoming, outgoing) if incoming and outgoing else -2.0
                    return score, -neighbor, -candidate_edge

                next_vertex, edge_id = max(candidates, key=continuation_score)

            unused.remove(edge_id)
            if next_vertex == start:
                closed = len(path) >= 3
                break
            if next_vertex in path:
                break
            path.append(next_vertex)
            previous, current = current, next_vertex

        if closed:
            loops.append(path)

    return loops


def _ground_xy(vertex):
    """Return the point after the game's documented ground projection."""
    x, row, z = vertex.point
    return x + GROUND_PROJECTION_X * z, row - 0.70 * z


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
    projected = [_ground_xy(vertex) for vertex in vertices]
    count = len(projected)
    for first_index in range(count):
        a = projected[first_index]
        b = projected[(first_index + 1) % count]
        for second_index in range(first_index + 1, count):
            if second_index in {first_index, (first_index + 1) % count}:
                continue
            if first_index == 0 and second_index == count - 1:
                continue
            c = projected[second_index]
            d = projected[(second_index + 1) % count]
            if _segments_intersect(a, b, c, d):
                return True
    return False


def _loop_area2(vertices):
    projected = [_ground_xy(vertex) for vertex in vertices]
    area = 0.0
    for index, (x1, y1) in enumerate(projected):
        x2, y2 = projected[(index + 1) % len(projected)]
        area += x1 * y2 - x2 * y1
    return int(round(area * 1000.0))


def _safe_bridge_clear(first, second, contours, bridges):
    """Reject bridge segments that cross any contour or an earlier bridge."""
    a = _ground_xy(first)
    b = _ground_xy(second)
    for contour in contours:
        loop = contour.vertices
        for index, vertex in enumerate(loop):
            c = _ground_xy(vertex)
            d = _ground_xy(loop[(index + 1) % len(loop)])
            if c == a or d == a or c == b or d == b:
                continue
            if _segments_intersect(a, b, c, d):
                return False
    for old_a, old_b in bridges:
        c, d = _ground_xy(old_a), _ground_xy(old_b)
        if a in (c, d) or b in (c, d):
            continue
        if _segments_intersect(a, b, c, d):
            return False
    return True


def _build_safe_bridge_tree(contours):
    """Connect contour loops with a non-crossing minimum spanning tree."""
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

    while len(connected) < len(contours):
        best = None
        for parent_index in sorted(connected):
            for child_index in range(len(contours)):
                if child_index in connected:
                    continue
                parent = contours[parent_index]
                child = contours[child_index]
                for parent_vertex in parent.vertices:
                    for child_vertex in child.vertices:
                        if not _safe_bridge_clear(parent_vertex, child_vertex, contours, bridges):
                            continue
                        distance = math.dist(_ground_xy(parent_vertex), _ground_xy(child_vertex))
                        candidate = (
                            distance, parent_index, child_index,
                            parent_vertex.uid, child_vertex.uid,
                        )
                        if best is None or candidate < best:
                            best = candidate
        if best is None:
            raise RuntimeError(
                "Shadow Volume contours cannot be connected without a crossing bridge. "
                "Use Alpha-Based mode for overlapping or highly fragmented geometry."
            )

        _distance, parent_index, child_index, parent_uid, child_uid = best
        parent_vertex = next(v for v in contours[parent_index].vertices if v.uid == parent_uid)
        child_vertex = next(v for v in contours[child_index].vertices if v.uid == child_uid)
        parent_vertex.protected = True
        child_vertex.protected = True
        children[parent_index].setdefault(parent_uid, []).append((child_index, child_uid))
        bridges.append((parent_vertex, child_vertex))
        connected.add(child_index)

    for mapping in children:
        for anchor_uid in mapping:
            mapping[anchor_uid].sort(key=lambda item: item[0])
    return root, children


def build_shadow_points_from_geometry(mesh_sources, projector, *, max_points=MAX_SHADOW_POINTS):
    """Build VID shadow points from ``(world_vertices, faces)`` mesh sources.

    ``projector`` converts a world-space XYZ tuple to ``(x, row, z)`` pixel
    coordinates. Face normals are classified only after those coordinates are
    converted to VID space ``(x, row + z, z)``; this is essential because the
    game's shadow direction is defined in that screen-aligned coordinate system,
    not in Blender world axes. The function is Blender-independent and can be
    tested with plain geometry. Each input mesh is classified independently; disconnected loops
    are stitched using validated zero-width bridges.
    """
    contours = []
    next_uid = 0
    for world_vertices, faces in mesh_sources:
        if not world_vertices or not faces:
            continue
        projected_pixels = [projector(point) for point in world_vertices]
        if any(point is None for point in projected_pixels):
            # A non-finite projected vertex invalidates its source mesh rather
            # than silently changing the mesh topology.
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

            # Remove harmless repeated vertices while retaining the original order.
            deduplicated = []
            seen_segments = set()
            for vertex in vertices:
                key = vertex.point
                if key not in seen_segments:
                    deduplicated.append(vertex)
                    seen_segments.add(key)
            vertices = deduplicated
            if len(vertices) < 3:
                continue

            if _loop_self_intersects(vertices):
                raise RuntimeError(
                    "Shadow Volume produced a self-intersecting ground projection. "
                    "Check mesh winding/topology or use Alpha-Based mode."
                )
            area2 = _loop_area2(vertices)
            if area2 == 0:
                continue
            # Positive area is clockwise in the VID's top-to-bottom image space.
            if area2 < 0:
                vertices.reverse()
                area2 = -area2

            simplified = _alpha._simplify_loop_3d(
                vertices, GEOMETRY_SIMPLIFY_TOLERANCE
            )
            simplified = _alpha._simplify_low_turn_vertices(
                simplified,
                GEOMETRY_SIMPLIFY_TOLERANCE,
                _alpha.MIN_TURN_DEGREES,
            )
            if len(simplified) < 3:
                continue
            if _loop_self_intersects(simplified):
                # The unsimplified contour is valid; retain it rather than
                # introducing a crossing through geometric simplification.
                simplified = vertices
            contours.append(_alpha._Contour(simplified, area2))

    if not contours:
        return []

    root, children = _build_safe_bridge_tree(contours)
    max_points = max(3, min(MAX_SHADOW_POINTS, int(max_points)))
    bridge_count = max(0, len(contours) - 1)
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

    points = build_shadow_points_from_geometry(mesh_sources, project_world_point)
    if not points:
        raise RuntimeError(
            "Shadow Volume did not produce a closed silhouette. Check mesh normals and topology, "
            "or use Alpha-Based mode for open/transparent geometry."
        )
    return points
