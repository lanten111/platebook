"""Prepare a fresh integration /config directory before the container starts.

Creates the database schema and registers the test plate (5AU5341) so
continuous mode's setup check sees a completed configuration immediately and
its MQTT publisher connects at startup instead of waiting for the first retry.
Run inside the PlateBook image with the config directory mounted at /config.
"""
from modules.bootstrap.app_setup import setup_db, setup_dir
from modules.configuration.settings import get_yaml_config
from modules.services.plates_service import create_plate, get_plates
from platebook.metrics.store import init_metrics_db


def main():
    config = get_yaml_config()
    setup_dir(config)
    setup_db(config)
    init_metrics_db(config)
    number = "5AU5341"
    plates = get_plates(config) or []
    if not any(str(p.get("number") or "").upper() == number for p in plates):
        create_plate(
            config,
            vehicle_brand="Integration",
            vehicle_model="TestCar",
            vehicle_owner="CI",
            plate_number=number,
            enabled=1,
        )
    print(f"seeded integration config at {getattr(config, 'config_dir', None)} with plate {number}")


if __name__ == "__main__":
    main()
