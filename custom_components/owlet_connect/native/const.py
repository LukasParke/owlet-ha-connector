"""Constants for the vendored native streaming runtime."""

from __future__ import annotations

from typing import Final

# Version of the clean-room helper runtime release (from ha-owlet-cam) whose
# binaries this code drives.
EXPECTED_HELPER_VERSION: Final = "0.9.4"
# Release tag on this repository that carries the helper binaries and checksums.
HELPER_RELEASE_TAG: Final = "helper-0.9.4"
DEFAULT_ENABLE_AUDIO: Final = False
DEFAULT_EXPERIMENTAL_LOCAL_SENSORS: Final = True
