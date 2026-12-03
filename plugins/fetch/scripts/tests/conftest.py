"""Shared fixtures for the fetch scripts' tests."""

import pytest


@pytest.fixture(autouse=True)
def _not_capture_mode(monkeypatch):
    """The capture worker's host sets PP_CAPTURE; every suite pins the interactive behaviour unless a test opts in."""
    monkeypatch.delenv("PP_CAPTURE", raising=False)
