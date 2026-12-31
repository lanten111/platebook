"""Benchmark/debug mode names and legacy aliases."""

DEBUG_MODES = ("frigate", "continuous")
LEGACY_DEBUG_MODES = {"alpr": "frigate", "car": "continuous"}


def normalize_debug_mode(mode, default=None):
    """Map current + legacy bench mode names to 'frigate'/'continuous'."""
    m = str(mode or "").strip().lower()
    if not m:
        return default
    m = LEGACY_DEBUG_MODES.get(m, m)
    return m if m in DEBUG_MODES else None
