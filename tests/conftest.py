"""Gemeinsame Test-Fixtures.

Die Domain-Registry liest normalerweise data/config.yaml. In Tests wird sie
auf die eingebauten Standard-Domains festgenagelt, damit kein Test eine
Config-Datei anlegt oder von der lokalen Konfiguration abhängt.
"""

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import domains  # noqa: E402


@pytest.fixture(autouse=True)
def default_domains(monkeypatch):
    """Registry mit Standard-Domains, unabhängig von config.yaml."""
    monkeypatch.setattr(domains, "_cache", domains._build(None))
    yield
