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
