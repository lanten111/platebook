import importlib

import modules.version as version


def test_app_version_matches_image_tag_when_baked_in(monkeypatch):
    """Deployed images pass IMAGE_TAG as a Docker build arg so the app's
    reported version equals the image tag (branch tag on prerelease, semver
    release tag on main)."""
    monkeypatch.setenv("IMAGE_TAG", "polygon-zones")
    importlib.reload(version)
    assert version.APP_VERSION == "polygon-zones"


def test_app_version_falls_back_to_semver_locally(monkeypatch):
    monkeypatch.delenv("IMAGE_TAG", raising=False)
    importlib.reload(version)
    assert version.APP_VERSION == version.__version__
    assert version.__version__[0].isdigit()  # clean semver, no beta prefix
