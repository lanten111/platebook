import uuid
from datetime import datetime, timedelta

from platebook.logger import setup_logger
from platebook.queries.queries import (
    insert_into_table,
    update_table,
    select_from_table_dict,
    delete_from_table,
)

logger = setup_logger(__name__)

TIMESTAMP_FORMAT = "%Y-%m-%d %H:%M:%S.%f"


def _as_flag(value):
    if isinstance(value, str):
        return 1 if value.strip().lower() in ("1", "true", "yes", "on") else 0
    return 1 if value else 0


def _parse_timestamp(value):
    if isinstance(value, datetime):
        return value
    if not value:
        return None
    text = str(value).strip()
    for candidate in (text, text.replace("T", " ")):
        for fmt in (TIMESTAMP_FORMAT, "%Y-%m-%d %H:%M:%S"):
            try:
                return datetime.strptime(candidate, fmt)
            except ValueError:
                pass
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def _resolve_expiry_hours(config, guest_expiry_hours=None):
    raw = guest_expiry_hours
    if raw in (None, ""):
        raw = getattr(config, "guest_plate_expiry_hours", None)
    if raw in (None, ""):
        raw = 24
    try:
        hours = float(raw)
    except (TypeError, ValueError):
        return 24
    return hours if hours > 0 else 24


def guest_expiry_for_update(config, existing_plate, expiry_hours=None, is_guest=None, enabling=False):
    """The ``expires_at`` value to store for a plate update, or None to keep
    the current one.

    - An explicit duration (hours) always (re)starts the guest window.
    - A guest plate that is enabled again restarts an expired (or missing)
      window with the configured default duration; a still-valid window
      keeps its remaining time.
    - Non-guest plates and disabling never change the window.
    """
    plate = existing_plate or {}
    if is_guest is None:
        if not enabling or not _as_flag(plate.get("is_guest")):
            return None
    elif not _as_flag(is_guest):
        return None

    def _window(hours):
        return (datetime.now() + timedelta(hours=hours)).strftime(TIMESTAMP_FORMAT)

    if expiry_hours not in (None, ""):
        try:
            hours = float(expiry_hours)
        except (TypeError, ValueError):
            hours = 0
        if hours > 0:
            return _window(hours)

    if _as_flag(is_guest) == 1 and not plate.get("expires_at"):
        # a guest without any duration yet: start the configured default window
        return _window(_resolve_expiry_hours(config))

    if enabling:
        current = _parse_timestamp(plate.get("expires_at"))
        if current is None or current <= datetime.now():
            # re-enabling an expired guest plate: a fresh window from now —
            # the old one would be disabled again immediately by the scheduler
            return _window(_resolve_expiry_hours(config))

    return None


def create_plate(
    config,
    vehicle_brand,
    vehicle_model,
    vehicle_owner,
    plate_number,
    enabled=1,
    is_guest=0,
    expires_at=None,
    guest_expiry_hours=None,
):
    plate_id = str(uuid.uuid4())
    now = datetime.now()
    is_guest = _as_flag(is_guest)
    if is_guest:
        if expires_at is None:
            hours = _resolve_expiry_hours(config, guest_expiry_hours)
            expires_at = (now + timedelta(hours=hours)).strftime(TIMESTAMP_FORMAT)
    else:
        expires_at = None
    columns = (
        "plate_id, vehicle_brand, vehicle_model, vehicle_owner, number, enabled, "
        "is_guest, expires_at, created_at, updated_at"
    )
    values = [
        plate_id,
        vehicle_brand,
        vehicle_model,
        vehicle_owner,
        plate_number,
        _as_flag(enabled),
        is_guest,
        expires_at,
        now,
        now,
    ]
    insert_into_table(config, columns=columns, values=values, table=config.plates_table_name)
    return {
        "plate_id": plate_id,
        "vehicle_brand": vehicle_brand,
        "vehicle_model": vehicle_model,
        "vehicle_owner": vehicle_owner,
        "number": plate_number,
        "enabled": _as_flag(enabled),
        "is_guest": is_guest,
        "expires_at": expires_at,
        "created_at": now,
        "updated_at": now,
    }


def update_plate(
    config,
    plate_id,
    vehicle_brand=None,
    vehicle_model=None,
    vehicle_owner=None,
    plate_number=None,
    enabled=None,
    last_seen_at=None,
    is_guest=None,
    expires_at=None,
    clear_expires_at=False,
):
    plate = get_plates(config, plate_id)
    if not plate:
        return None

    now = datetime.now()
    if enabled is not None:
        enabled = _as_flag(enabled)
    if is_guest is not None:
        is_guest = _as_flag(is_guest)
    fields = {
        "vehicle_brand": vehicle_brand,
        "vehicle_model": vehicle_model,
        "vehicle_owner": vehicle_owner,
        "number": plate_number,
        "last_seen_at": last_seen_at,
        "enabled": enabled,
        "is_guest": is_guest,
        "expires_at": expires_at,
        "updated_at": now,
    }

    updates = [f"{k} = ?" for k, v in fields.items() if v is not None]
    params = [v for k, v in fields.items() if v is not None]
    if clear_expires_at and expires_at is None:
        updates.append("expires_at = NULL")

    if not updates:
        return plate

    set_clause = ", ".join(updates)
    where_clause = "plate_id = ?"
    params.append(plate_id)

    update_table(
        config,
        set_clause=set_clause,
        where=where_clause,
        params=params,
        table=config.plates_table_name,
    )
    return get_plates(config, plate_id)


def get_plates(config, plate_id=None):
    if plate_id:
        return select_from_table_dict(
            config, where="plate_id = ?", params=(plate_id,),
            table=config.plates_table_name)
    plates = select_from_table_dict(config, table=config.plates_table_name, return_list=True)
    return plates or []


def expire_guest_plates(config, now=None):
    """Disable or delete guest plates whose expiry time has passed.

    The action is controlled by ``config.guest_plate_expiry_action``
    ("disable" or "delete"; defaults to "disable"). Returns the list of
    expired plate_ids that were processed.
    """
    current = now or datetime.now()
    action = str(getattr(config, "guest_plate_expiry_action", "disable") or "disable").strip().lower()
    if action not in ("disable", "delete"):
        action = "disable"

    expired_ids = []
    for plate in get_plates(config) or []:
        if not _as_flag(plate.get("is_guest")):
            continue
        expires_at = _parse_timestamp(plate.get("expires_at"))
        if expires_at is None or expires_at > current:
            continue

        plate_id = plate.get("plate_id")
        if not plate_id:
            continue
        if action == "delete":
            delete_plate(config, plate_id)
            logger.info(f"Guest plate {plate.get('number') or plate_id} expired and was deleted")
        else:
            if _as_flag(plate.get("enabled")) == 0:
                continue
            update_plate(config, plate_id, enabled=0)
            logger.info(f"Guest plate {plate.get('number') or plate_id} expired and was disabled")
        expired_ids.append(plate_id)
    return expired_ids


def delete_plate(config, plate_id):
    delete_from_table(
        config, where="plate_id = ?", params=(plate_id,),
        table=config.plates_table_name)
    return True
