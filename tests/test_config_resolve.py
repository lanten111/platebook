# python
import os

from modules.configuration.settings import get_yaml_config, save_yaml_config


def test_resolved_paths_survive_save_reload_roundtrip(tmp_path, monkeypatch):
    """Regression: saving config used to re-prefix relative paths on every
    save, doubling them (config/config/config/...) with each reload."""
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    (config_dir / "config.yml").write_text(
        "plate_recogniser:\n"
        "  db_path: config/platebook.db\n"
        "  snapshots_path: config/snapshots\n"
        "  clips_path: config/clips\n"
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("LOCAL", "true")
    # The Docker build runs pytest with SKIP_CONFIG=true; this test needs a
    # real Config object, not the empty dict returned in that mode.
    monkeypatch.delenv("SKIP_CONFIG", raising=False)

    cfg = get_yaml_config()
    save_yaml_config(cfg)
    cfg2 = get_yaml_config()

    assert cfg2.db_path == cfg.db_path == "config/platebook.db"
    assert cfg2.snapshots_path == "config/snapshots"
    assert cfg2.clips_path == "config/clips"
    # written YAML keeps the single-prefixed values
    text = (config_dir / "config.yml").read_text()
    assert "config/config/" not in text


def _load_with_plate_config(tmp_path, monkeypatch, body):
    config_dir = tmp_path / "config"
    config_dir.mkdir(exist_ok=True)
    (config_dir / "config.yml").write_text("plate_recogniser:\n" + body)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("LOCAL", "true")
    monkeypatch.delenv("SKIP_CONFIG", raising=False)
    return get_yaml_config(), config_dir / "config.yml"


def test_executors_are_bounded(tmp_path, monkeypatch):
    cfg, _ = _load_with_plate_config(tmp_path, monkeypatch, "  logger_level: INFO\n")

    assert cfg.executor._max_workers == 16
    assert cfg.replay_executor._max_workers == 2


def test_frigate_mqtt_topic_defaults_to_frigate(tmp_path, monkeypatch):
    cfg, _ = _load_with_plate_config(tmp_path, monkeypatch, "  logger_level: INFO\n")
    assert cfg.frigate_mqtt_topic == "frigate"


def test_legacy_main_topic_migrates_on_load_and_save(tmp_path, monkeypatch):
    cfg, config_path = _load_with_plate_config(tmp_path, monkeypatch, "  main_topic: frigate/custom\n")

    assert cfg.frigate_mqtt_topic == "frigate/custom"

    save_yaml_config(cfg)
    text = config_path.read_text()
    assert "frigate_mqtt_topic: frigate/custom" in text
    assert "main_topic:" not in text


def test_direction_settings_survive_yaml_and_api_updates(tmp_path, monkeypatch):
    """The growth percentage (global) and direction_invert (per camera) must
    round-trip through YAML load/save and apply_config_updates."""
    from modules.configuration.settings import apply_config_updates, config_to_dict

    config_dir = tmp_path / "config"
    config_dir.mkdir()
    (config_dir / "config.yml").write_text(
        "plate_recogniser:\n"
        "  continuous_direction_growth: 25\n"
        "  cameras:\n"
        "    - name: outside_gate\n"
        "      direction_invert: false\n"
        "    - name: outside_street\n"
        "      direction_invert: true\n"
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("LOCAL", "true")
    monkeypatch.delenv("SKIP_CONFIG", raising=False)

    config = get_yaml_config()
    assert config.continuous_direction_growth == 25
    assert [c.direction_invert for c in config.cameras] == [False, True]
    saved = config_to_dict(config)["plate_recogniser"]
    assert saved["continuous_direction_growth"] == 25
    assert saved["cameras"][1]["direction_invert"] is True

    updated = apply_config_updates(config, {"plate_recogniser": {
        "continuous_direction_growth": 40,
        "cameras": [
            {"name": "outside_gate", "direction_invert": True},
            {"name": "outside_street", "direction_invert": False},
        ],
    }})
    assert updated.continuous_direction_growth == 40
    assert [c.direction_invert for c in updated.cameras] == [True, False]


def test_config_normalizes_numeric_booleans_and_events_table(tmp_path, monkeypatch):
    cfg, _ = _load_with_plate_config(tmp_path, monkeypatch, """
  events_table_name: custom_events
  fuzzy_match: "0.8"
  mqtt_auth_enabled: "false"
  frame_skip: "7"
  days_to_keep_media: "9"
  continuous_vehicle_confidence: "1.5"
""")
    assert cfg.events_table_name == "custom_events"
    assert cfg.fuzzy_match == 0.8
    assert cfg.mqtt_auth_enabled is False
    assert cfg.frame_skip == 7
    assert cfg.days_to_keep_media == 9
    assert cfg.continuous_vehicle_confidence == 1.0


def test_config_legacy_singular_event_table_and_fuzzy_default(tmp_path, monkeypatch):
    cfg, _ = _load_with_plate_config(tmp_path, monkeypatch, """
  event_table_name: legacy_events
  frame_skip: invalid
""")
    assert cfg.events_table_name == "legacy_events"
    assert cfg.fuzzy_match == 0.9
    assert cfg.frame_skip == 5
    assert cfg.days_to_keep_media == 7
    assert cfg.schedular_interval_in_minutes == 60


def test_apply_config_updates_normalizes_and_preserves_legacy_keys(tmp_path, monkeypatch):
    from modules.configuration.settings import Config, apply_config_updates
    cfg = Config()
    apply_config_updates(cfg, {"plate_recogniser": {
        "event_table_name": "old_events",
        "fuzzy_match": "1.7",
        "mqtt_auth_enabled": "no",
        "frame_skip": 0,
        "days_to_keep_media": "bad",
    }})
    assert cfg.events_table_name == "old_events"
    assert cfg.fuzzy_match == 1.0
    assert cfg.mqtt_auth_enabled is False
    assert cfg.frame_skip == 1
    assert cfg.days_to_keep_media == 7


def test_keep_min_events_round_trip(tmp_path, monkeypatch):
    from modules.configuration.settings import apply_config_updates, Config
    cfg, _ = _load_with_plate_config(tmp_path, monkeypatch, "  keep_min_events: \"75\"\n")
    assert cfg.keep_min_events == 75
    apply_config_updates(cfg, {"plate_recogniser": {"keep_min_events": "-3"}})
    assert cfg.keep_min_events == 0
    assert Config().keep_min_events == 50
