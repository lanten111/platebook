"""Pre-download configured ML models instead of fetching them mid-detection.

The upstream libraries download model files when a detector/recognizer is
constructed. fast-alpr's detector and OCR are built in ``get_alpr()`` at
startup, but the continuous-mode vehicle detector is built lazily on the first
vehicle check — which stalls a live episode while ~120 MB is fetched.

These helpers call the libraries' own hub ``download_model`` functions so the
files land in exactly the cache directories the detectors read from:

* ``~/.cache/open-image-models/<model>/``  (plate detector + vehicle detector)
* ``~/.cache/fast-plate-ocr/<model>/``     (OCR model + plate config)

Once cached, construction is instant and no download happens during a run.
"""
from platebook.logger import setup_logger

logger = setup_logger(__name__)

# Same fallbacks the rest of the app uses (modules/config.py: FastAlprConfig /
# DEFAULT_CONFIG). Used when an older config.yml has no fast_alpr section.
DEFAULT_PLATE_DETECTOR_MODEL = "yolo-v9-t-640-license-plate-end2end"
DEFAULT_OCR_MODEL = "cct-s-v2-global-model"
DEFAULT_VEHICLE_MODEL = "rf-detr-nano-384-coco"

_FALSEY = ("false", "0", "no", "off", "")


def _value(config, key, default=None):
    """Read a top-level key from a Config object or a raw config dict."""
    if config is None:
        return None
    if isinstance(config, dict):
        pr = config.get("plate_recogniser") or {}
        if key in pr:
            return pr[key]
        return config.get(key, default)
    return getattr(config, key, default)


def _fast_alpr_value(config, key):
    if isinstance(config, dict):
        pr = config.get("plate_recogniser") or {}
        return (pr.get("fast_alpr") or {}).get(key)
    fast_alpr = getattr(config, "fast_alpr", None)
    return getattr(fast_alpr, key, None)


def _enabled(config) -> bool:
    value = _value(config, "preload_models", True)
    if isinstance(value, str):
        return value.strip().lower() not in _FALSEY
    return True if value is None else bool(value)


def _configured_models(config):
    plate = _fast_alpr_value(config, "plate_detector_model") or DEFAULT_PLATE_DETECTOR_MODEL
    ocr = _fast_alpr_value(config, "ocr_model") or DEFAULT_OCR_MODEL
    vehicle = _value(config, "continuous_vehicle_model") or DEFAULT_VEHICLE_MODEL
    return plate, ocr, vehicle


def _download_detection_model(name: str, force: bool):
    """Download a plate-detector / vehicle-detector ONNX (open-image-models)."""
    from open_image_models.detection.core.hub import download_model

    return download_model(name, force_download=force)


def _download_ocr_model(name: str, force: bool):
    """Download an OCR model and its plate config (fast-plate-ocr)."""
    from fast_plate_ocr.inference.hub import download_model

    return download_model(name, force_download=force)


def download_configured_models(config, force: bool = False) -> list[dict]:
    """Download every model referenced by the current configuration.

    Always returns one status entry per model and never raises: a failed
    download is logged and reported so startup (or the API caller) can carry
    on. The existing lazy loaders remain the fallback for failed models.
    """
    plate_model, ocr_model, vehicle_model = _configured_models(config)
    jobs = (
        ("plate_detector", plate_model, _download_detection_model),
        ("ocr", ocr_model, _download_ocr_model),
        ("vehicle_detector", vehicle_model, _download_detection_model),
    )

    results = []
    for kind, name, downloader in jobs:
        result = {"kind": kind, "model": name, "status": "ok", "paths": [], "error": None}
        try:
            paths = downloader(name, force=force)
            if isinstance(paths, (list, tuple)):
                result["paths"] = [str(path) for path in paths]
            elif paths is not None:
                result["paths"] = [str(paths)]
        except Exception as exc:
            result["status"] = "failed"
            result["error"] = str(exc)
            logger.warning("Could not pre-download %s model '%s': %s", kind, name, exc)
        else:
            logger.info("Model ready (%s): %s -> %s", kind, name, ", ".join(result["paths"]) or "cache")
        results.append(result)

    ok = sum(1 for r in results if r["status"] == "ok")
    logger.info("Model pre-download finished: %d/%d ready", ok, len(results))
    return results


def preload_models_on_start(config) -> list[dict]:
    """Startup hook: download models only when ``preload_models`` is enabled."""
    if not _enabled(config):
        logger.info("Model pre-download disabled (preload_models=false); models load on demand")
        return []
    return download_configured_models(config)
