"""Logging setup."""
from __future__ import annotations

import logging
import sys

from app.core.config import get_settings


def setup_logging(name: str = "beatsync") -> logging.Logger:
    level = getattr(logging, get_settings().log_level.upper(), logging.INFO)
    root = logging.getLogger()
    if not root.handlers:
        h = logging.StreamHandler(sys.stdout)
        h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s [%(name)s] %(message)s"))
        root.addHandler(h)
    root.setLevel(level)
    for noisy in ("numba", "matplotlib", "PIL", "pyscenedetect"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    return logging.getLogger(name)
