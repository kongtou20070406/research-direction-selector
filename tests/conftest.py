"""Isolate pytest runs from the user's host RDS_PROFILE and real Obsidian vault."""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _isolate_host_rds_profile(monkeypatch):
    monkeypatch.delenv("RDS_PROFILE", raising=False)
