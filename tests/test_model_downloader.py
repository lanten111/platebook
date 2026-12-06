from types import SimpleNamespace

import modules.model_downloader as downloader
from modules.configuration.settings import Config, FastAlprConfig, apply_config_updates, config_to_dict


def _config(**overrides):
    cfg = Config(
        fast_alpr=FastAlprConfig(
            plate_detector_model="yolo-v9-t-640-license-plate-end2end",
            ocr_model="cct-s-v2-global-model",
        ),
        continuous_vehicle_model="rf-detr-nano-384-coco",
        preload_models=True,
    )
    for key, value in overrides.items():
        setattr(cfg, key, value)
    return cfg


def test_downloads_all_configured_models(monkeypatch):
    detection_calls = []
    ocr_calls = []

    def fake_detection(name, force):
        detection_calls.append((name, force))
        return f"/cache/open-image-models/{name}/model.onnx"

    def fake_ocr(name, force):
        ocr_calls.append((name, force))
        return (f"/cache/fast-plate-ocr/{name}/model.onnx",
                f"/cache/fast-plate-ocr/{name}/config.yaml")

    monkeypatch.setattr(downloader, "_download_detection_model", fake_detection)
    monkeypatch.setattr(downloader, "_download_ocr_model", fake_ocr)

    results = downloader.download_configured_models(_config())

    assert detection_calls == [
        ("yolo-v9-t-640-license-plate-end2end", False),
        ("rf-detr-nano-384-coco", False),
    ]
    assert ocr_calls == [("cct-s-v2-global-model", False)]
    assert [r["kind"] for r in results] == ["plate_detector", "ocr", "vehicle_detector"]
    assert all(r["status"] == "ok" for r in results)
    assert results[1]["paths"] == [
        "/cache/fast-plate-ocr/cct-s-v2-global-model/model.onnx",
        "/cache/fast-plate-ocr/cct-s-v2-global-model/config.yaml",
    ]


def test_force_is_forwarded(monkeypatch):
    calls = []
    monkeypatch.setattr(
        downloader, "_download_detection_model",
        lambda name, force: calls.append((name, force)) or "/cache/model.onnx",
    )
    monkeypatch.setattr(
        downloader, "_download_ocr_model",
        lambda name, force: calls.append((name, force)) or "/cache/ocr.onnx",
    )

    downloader.download_configured_models(_config(), force=True)

    assert calls and all(force is True for _, force in calls)


def test_one_failed_model_does_not_block_the_others(monkeypatch):
    def fake_detection(name, force):
        if name == "rf-detr-nano-384-coco":
            raise RuntimeError("network down")
        return "/cache/model.onnx"

    monkeypatch.setattr(downloader, "_download_detection_model", fake_detection)
    monkeypatch.setattr(downloader, "_download_ocr_model", lambda name, force: "/cache/ocr.onnx")

    results = downloader.download_configured_models(_config())

    statuses = {r["kind"]: r["status"] for r in results}
    assert statuses == {
        "plate_detector": "ok",
        "ocr": "ok",
        "vehicle_detector": "failed",
    }
    assert "network down" in results[2]["error"]


def test_startup_hook_respects_flag(monkeypatch):
    called = []
    monkeypatch.setattr(
        downloader, "download_configured_models",
        lambda config, force=False: called.append(config) or [],
    )

    assert downloader.preload_models_on_start(_config(preload_models=True)) == []
    assert len(called) == 1

    for disabled in (False, "false", "FALSE", "0", "no", "off", ""):
        assert downloader.preload_models_on_start(_config(preload_models=disabled)) == []
    assert len(called) == 1  # no further downloads for any disabled value


def test_missing_model_names_use_app_defaults(monkeypatch):
    seen = []
    monkeypatch.setattr(
        downloader, "_download_detection_model",
        lambda name, force: seen.append(name) or "/cache/model.onnx",
    )
    monkeypatch.setattr(downloader, "_download_ocr_model", lambda name, force: "/cache/ocr.onnx")

    downloader.download_configured_models(
        SimpleNamespace(fast_alpr=SimpleNamespace(plate_detector_model=None, ocr_model=None))
    )

    assert seen == [
        downloader.DEFAULT_PLATE_DETECTOR_MODEL,
        downloader.DEFAULT_VEHICLE_MODEL,
    ]


def test_preload_models_config_option_round_trips():
    config = Config()
    assert config.preload_models is True
    assert config_to_dict(config)["plate_recogniser"]["preload_models"] is True

    updated = apply_config_updates(config, {"plate_recogniser": {"preload_models": False}})
    assert updated.preload_models is False
    assert config_to_dict(updated)["plate_recogniser"]["preload_models"] is False
