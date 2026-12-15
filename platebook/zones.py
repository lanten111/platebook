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


def zones_at(x, y, polygons, roles=None):
    """Return names of zones containing the point, optionally filtered by role."""
    names = []
    for zone in _as_list(polygons):
        role = str(zone.get("role") or "include").strip().lower()
        if roles is not None and role not in roles:
            continue
        if point_in_polygon(x, y, zone.get("points") or []):
            names.append(str(zone.get("name") or ""))
    return [name for name in names if name]


def zone_flags(x, y, polygons):
    roles = {}
    for zone in _as_list(polygons):
        role = str(zone.get("role") or "include").strip().lower()
        roles.setdefault(role, []).append(zone)
    return {
        "included": any(
            point_in_polygon(x, y, z.get("points") or []) for z in roles.get("include", [])
        ),
        "has_include": bool(roles.get("include")),
        "excluded": any(
            point_in_polygon(x, y, z.get("points") or []) for z in roles.get("exclude", [])
        ),
        "trigger": zones_at(x, y, roles.get("trigger")),
        "first": zones_at(x, y, roles.get("first")),
        "last": zones_at(x, y, roles.get("last")),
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


def anchor_from_box(box, width, height):
    """Normalized bottom-center of a bounding box (ground-contact proxy)."""
    if not box or not width or not height:
        return None
    x1, y1, x2, y2 = box
    return ((x1 + x2) / 2.0 / float(width), y2 / float(height))


def vehicle_anchor(detection, width, height):
    return anchor_from_box(_box_coords(detection), width, height)


def _point_allowed(x, y, polygons):
    flags = zone_flags(x, y, polygons)
    if flags["excluded"]:
        return False
    if flags["has_include"] and not flags["included"]:
        return False
    return True


def filter_vehicle_detections(detections, polygons, width, height):
    """Keep only vehicle detections whose anchor is inside the include zones."""
    if not _as_list(polygons):
        return list(detections or [])
    kept = []
    for detection in detections or []:
        anchor = vehicle_anchor(detection, width, height)
        if anchor is None or _point_allowed(anchor[0], anchor[1], polygons):
            kept.append(detection)
    return kept


def filter_plate_results(results, polygons, width, height):
    """Keep only plate reads whose box anchor is inside the include zones."""
    if not _as_list(polygons):
        return list(results or [])
    kept = []
    for result in results or []:
        box = _box_coords(getattr(result, "detection", None))
        anchor = anchor_from_box(box, width, height)
        if anchor is None or _point_allowed(anchor[0], anchor[1], polygons):
            kept.append(result)
    return kept


def update_zone_sequence(sequence, x, y, polygons):
    """Append newly entered zone names to an event's crossing sequence."""
    sequence = list(sequence or [])
    names = zones_at(x, y, polygons)
    for name in names:
        normalized = name.lower()
        if not sequence or str(sequence[-1]).lower() != normalized:
            sequence.append(name)
    return sequence[-20:]


def direction_names(camera):
    first = str(getattr(camera, "first_zone", None) or "").strip().lower()
    last = str(getattr(camera, "last_zone", None) or "").strip().lower()
    for zone in _as_list(getattr(camera, "polygons", None)):
        role = str(zone.get("role") or "").strip().lower()
        name = str(zone.get("name") or "").strip().lower()
        if role == "first":
            first = name
        elif role == "last":
            last = name
    return first, last


def resolve_direction_from_sequence(sequence, first_zone, last_zone):
    """Infer travel direction from the order of polygon crossings."""
    first_zone = str(first_zone or "").strip().lower()
    last_zone = str(last_zone or "").strip().lower()
    if not first_zone or not last_zone:
        return None
    names = [str(name).strip().lower() for name in (sequence or [])]
    first_idx = max((i for i, name in enumerate(names) if name == first_zone), default=None)
    last_idx = max((i for i, name in enumerate(names) if name == last_zone), default=None)
    if first_idx is None or last_idx is None or first_idx == last_idx:
        return None
    return "entering" if first_idx < last_idx else "exiting"
