"""How many photographs a reconstruction needs before it may start.

COLMAP estimates cameras from overlapping views; with too few photos (or several shots from the
same spot) it cannot register enough images. The minimum is a gate, not a promise: more photos
from different directions are what make a reconstruction work.
"""

from __future__ import annotations

from app.core.config import get_settings

# The stage that consumes the photo set. Once it has completed, later stages can run (or be
# re-run) without re-checking, so existing jobs keep working whatever the minimum is.
CAMERA_ESTIMATION_STAGE_ID = 3


class TooFewPhotosError(Exception):
    """Raised when a run would start camera estimation with fewer photos than the minimum."""

    def __init__(self, count: int, minimum: int) -> None:
        super().__init__(too_few_photos_message(count, minimum))
        self.count = count
        self.minimum = minimum


def minimum_photos() -> int:
    return get_settings().min_reconstruction_photos


def too_few_photos_message(count: int, minimum: int) -> str:
    """User-facing text; the cloud API words its check the same way."""
    have = f"{count} photo" + ("" if count == 1 else "s")
    return (
        f"This job has {have}; at least {minimum} are needed. Take overlapping photos of the "
        "object from different directions (front, back, both sides, above and below), "
        "not several shots from the same spot."
    )


def check_photo_count(image_count: int, camera_estimation_done: bool) -> None:
    """Raise TooFewPhotosError unless the job may run its next stages."""
    if camera_estimation_done:
        return
    minimum = minimum_photos()
    if image_count < minimum:
        raise TooFewPhotosError(image_count, minimum)
