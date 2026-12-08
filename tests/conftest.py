"""Test fixtures.

Why we do not use pytest's built-in ``tmp_path`` here: ``tempfile.mkdtemp``
creates directories with mode ``0o700``, which on this machine produces an ACL
the current token cannot write to — ``sqlite3`` then fails with "unable to open
database file" and pytest's own temp dirs cannot even be enumerated. Building
the directory ourselves with default permissions avoids the whole class of
teardown errors.
"""

from __future__ import annotations

import os
import shutil
import uuid
from pathlib import Path

import pytest

WORKROOT = Path(__file__).resolve().parent.parent / ".work"


@pytest.fixture
def tmp_path() -> Path:
    WORKROOT.mkdir(exist_ok=True)
    d = WORKROOT / f"case-{uuid.uuid4().hex[:8]}"
    os.makedirs(d, exist_ok=True)
    try:
        yield d
    finally:
        shutil.rmtree(d, ignore_errors=True)
