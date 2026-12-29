import os

# clean semver, carried to main on merge (no beta/reset)
__version__ = "1.12.12"

# Deployed images get IMAGE_TAG baked in by the CI workflows, so the version
# the app reports is identical to its Docker image tag. Local/dev runs fall
# back to __version__.
APP_VERSION = os.getenv("IMAGE_TAG") or __version__
