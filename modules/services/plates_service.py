import uuid
from datetime import datetime

from platebook.logger import setup_logger
from platebook.queries.queries import (
    insert_into_table,
    update_table,
    select_from_table_dict,
    delete_from_table,
)

logger = setup_logger(__name__)


def create_plate(
    config,
    vehicle_brand,
    vehicle_model,
    vehicle_owner,
    plate_number,
    enabled=1,
    access_level=None,
):
    plate_id = str(uuid.uuid4())
    now = datetime.now()
    columns = "plate_id, vehicle_brand, vehicle_model, vehicle_owner, number, enabled, access_level, created_at, updated_at"
    values = [
        plate_id,
        vehicle_brand,
        vehicle_model,
        vehicle_owner,
        plate_number,
        enabled,
        access_level,
        now,
        now,
    ]
    insert_into_table(config, columns=columns, values=values, table=config.plates_table_name)


def update_plate(
    config,
    plate_id,
    vehicle_brand=None,
    vehicle_model=None,
    vehicle_owner=None,
    plate_number=None,
    enabled=None,
    access_level=None,
    last_seen_at=None,
):
    plate = get_plates(config, plate_id)
    if not plate:
        return None

    now = datetime.now()
    fields = {
        "vehicle_brand": vehicle_brand,
        "vehicle_model": vehicle_model,
        "vehicle_owner": vehicle_owner,
        "number": plate_number,
        "last_seen_at": last_seen_at,
        "enabled": enabled,
        "access_level": access_level,
        "updated_at": now,
    }

    updates = [f"{k} = ?" for k, v in fields.items() if v is not None]
    params = [v for v in fields.values() if v is not None]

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
        where_clause = f"plate_id = '{plate_id}'"
        plates = select_from_table_dict(config, where=where_clause, table=config.plates_table_name)
        return plates
    else:
        plates = select_from_table_dict(config, table=config.plates_table_name, return_list=True)
        if not plates:
            return []
        return plates


def delete_plate(config, plate_id):
    delete_from_table(config, where=f"plate_id = ?", params=(plate_id,), table=plate(config))


def plate(config):
    return config.plates_table_name
