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
    the detection area, and ``first_zone``/``last_zone`` define the entry/exit
    markers used for travel direction.
    """
    functions = {}

    def add(name, role):
        name = str(name or "").strip().lower()
        if name:
            functions.setdefault(name, set()).add(role)

    for name in _as_list(getattr(camera, "zones", None)):
        add(name, "include")
    add(getattr(camera, "first_zone", None), "first")
    add(getattr(camera, "last_zone", None), "last")
    return functions


def zone_flags(x, y, polygons, camera=None):
    """Where the point sits, relative to zones wired up by the camera fields."""
    functions = zone_functions(camera) if camera is not None else {}
    included = False
    has_include = False
    first, last = [], []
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
        if "first" in roles:
            first.append(name)
        if "last" in roles:
            last.append(name)
    return {
        "included": included,
        "has_include": has_include,
        "excluded": False,
        "first": first,
        "last": last,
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
    """Entry/exit zone names for travel direction, straight from the camera fields."""
    first = str(getattr(camera, "first_zone", None) or "").strip().lower()
    last = str(getattr(camera, "last_zone", None) or "").strip().lower()
    return first, last


def resolve_direction_from_sequence(sequence, first_zone, last_zone):
    """Infer travel direction from the order of polygon crossings.

    Called on every plate read, so direction is available as soon as the car
    is seen. Zones run from the house outwards: the first zone sits at the
    gate, the last zone at the street. A car ENTERING travels street → gate,
    so last_zone crossed before first_zone is entering; the reverse is
    exiting. With only one marker seen, the marker's role decides: being
    seen at the street marker means the car is on the way in; being seen
    only at the gate marker means it is heading back out."""
    first_zone = str(first_zone or "").strip().lower()
    last_zone = str(last_zone or "").strip().lower()
    if not first_zone or not last_zone:
        return None
    names = [str(name).strip().lower() for name in (sequence or [])]
    if not names:
        return None
    first_idx = max((i for i, name in enumerate(names) if name == first_zone), default=None)
    last_idx = max((i for i, name in enumerate(names) if name == last_zone), default=None)
    if first_idx is not None and last_idx is not None:
        if first_idx == last_idx:
            return None
        return "entering" if last_idx < first_idx else "exiting"
    if last_idx is not None:
        return "entering"   # the street marker — the car is on the way in
    if first_idx is not None:
        return "exiting"    # only the gate marker — the car is heading out
    return None
