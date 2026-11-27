"""Vercel entrypoint for AniDL API.

Vercel detects this file as the Python function and routes every path to it.
The real application lives in ``app/main.py``.
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.main import app  # noqa: E402,F401

__all__ = ["app"]
