"""Normalized polygon zones and geometry helpers.

All points are stored as ``[x, y]`` pairs in the range ``0..1`` relative to
the source frame, so camera resolution changes do not invalidate zones.
"""


def _as_list(value):
    """Treat non-list values (e.g. test doubles) as empty zone lists."""
    return list(value) if isinstance(value, (list, tuple)) else []


def point_in_polygon(x, y, polygon):
    """Ray-casting point-in-polygon test for a list of normalized points."""
    if not polygon or len(polygon) < 3:
        return False
    inside = False
    n = len(polygon)
    j = n - 1
    for i in range(n):
        xi, yi = float(polygon[i][0]), float(polygon[i][1])
        xj, yj = float(polygon[j][0]), float(polygon[j][1])
        if ((yi > y) != (yj > y)) and (
            x < (xj - xi) * (y - yi) / (yj - yi) + xi
        ):
            inside = not inside
        j = i
    return inside


def zones_at(x, y, polygons):
    """Return names of zones containing the point."""
    names = []
    for zone in _as_list(polygons):
        if point_in_polygon(x, y, zone.get("points") or []):
            names.append(str(zone.get("name") or ""))
    return [name for name in names if name]


def zone_functions(camera):
    """Map polygon zone names to their function, based on the camera's fields.

    A drawn zone means nothing on its own — where its name is referenced in
    the camera configuration decides what it does: ``zones`` makes it part of
    the detection area.
    """
    functions = {}

    def add(name, role):
        name = str(name or "").strip().lower()
        if name:
            functions.setdefault(name, set()).add(role)

    for name in _as_list(getattr(camera, "zones", None)):
        add(name, "include")
    return functions


def zone_flags(x, y, polygons, camera=None):
    """Where the point sits, relative to zones wired up by the camera fields."""
    functions = zone_functions(camera) if camera is not None else {}
    included = False
    has_include = False
    for zone in _as_list(polygons):
        name = str(zone.get("name") or "").strip()
        if not name:
            continue
        roles = functions.get(name.lower(), set())
        if "include" in roles:
            has_include = True
        if not point_in_polygon(x, y, zone.get("points") or []):
            continue
        if "include" in roles:
            included = True
    return {
        "included": included,
        "has_include": has_include,
        "excluded": False,
    }


def _box_coords(obj):
    if obj is None:
        return None
    box = getattr(obj, "bounding_box", None)
    if box is None and isinstance(obj, dict):
        box = obj.get("bounding_box") or obj.get("box")
    if box is None and isinstance(obj, (list, tuple)) and len(obj) >= 4:
        return tuple(float(v) for v in obj[:4])
    if box is None:
        return None
    if isinstance(box, dict):
        return tuple(float(box.get(k, 0)) for k in ("x1", "y1", "x2", "y2"))
    if isinstance(box, (list, tuple)) and len(box) >= 4:
        return tuple(float(v) for v in box[:4])
    try:
        return (
            float(getattr(box, "x1", 0)), float(getattr(box, "y1", 0)),
            float(getattr(box, "x2", 0)), float(getattr(box, "y2", 0)),
        )
    except (TypeError, ValueError):
        return None


def iou(box_a, box_b):
    """Intersection-over-union of two (x1, y1, x2, y2) boxes in any shared
    coordinate space. 0.0 when they don't overlap."""
    ax1, ay1, ax2, ay2 = box_a
    bx1, by1, bx2, by2 = box_b
    ix1, iy1 = max(ax1, bx1), max(ay1, by1)
    ix2, iy2 = min(ax2, bx2), min(ay2, by2)
    iw, ih = max(0, ix2 - ix1), max(0, iy2 - iy1)
    if iw <= 0 or ih <= 0:
        return 0.0
    inter = iw * ih
    area_a = max(0, ax2 - ax1) * max(0, ay2 - ay1)
    area_b = max(0, bx2 - bx1) * max(0, by2 - by1)
    union = area_a + area_b - inter
    return inter / union if union > 0 else 0.0


def anchor_from_box(box, width, height):
    """Normalized bottom-center of a bounding box (ground-contact proxy)."""
    if not box or not width or not height:
        return None
    x1, y1, x2, y2 = box
    return ((x1 + x2) / 2.0 / float(width), y2 / float(height))


def vehicle_anchor(detection, width, height):
    return anchor_from_box(_box_coords(detection), width, height)


def _point_allowed(x, y, polygons, camera=None):
    flags = zone_flags(x, y, polygons, camera)
    if flags["excluded"]:
        return False
    if flags["has_include"] and not flags["included"]:
        return False
    return True


def filter_vehicle_detections(detections, polygons, width, height, camera=None):
    """Keep only vehicle detections whose anchor is inside the include zones."""
    if not _as_list(polygons):
        return list(detections or [])
    kept = []
    for detection in detections or []:
        anchor = vehicle_anchor(detection, width, height)
        if anchor is None or _point_allowed(anchor[0], anchor[1], polygons, camera):
            kept.append(detection)
    return kept


def filter_plate_results(results, polygons, width, height, camera=None):
    """Keep only plate reads whose box anchor is inside the include zones."""
    if not _as_list(polygons):
        return list(results or [])
    kept = []
    for result in results or []:
        box = _box_coords(getattr(result, "detection", None))
        anchor = anchor_from_box(box, width, height)
        if anchor is None or _point_allowed(anchor[0], anchor[1], polygons, camera):
            kept.append(result)
    return kept
