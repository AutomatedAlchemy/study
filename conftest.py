"""Shared test helpers."""
import re
from pathlib import Path

import pytest

PRIVATE_TERMS = Path(__file__).resolve().parent / "data" / "private_terms.txt"


@pytest.fixture(autouse=True)
def no_quota_helper(monkeypatch, tmp_path):
    """No test asks for the real weekly quota."""
    monkeypatch.setenv("STUDY_QUOTA_HELPER", str(tmp_path / "no-quota-helper.py"))
    monkeypatch.setenv("STUDY_AGY_BUDGET_HELPER", str(tmp_path / "no-agy-budget-helper.py"))


@pytest.fixture
def find_private():
    """A function that lists the private names found in a text.

    Absolute home paths always count. Names of your own (folders, hosts, people) go into
    data/private_terms.txt, one regex per line; that file is never committed.
    """
    terms = [r"/home/\w+"]
    if PRIVATE_TERMS.exists():
        lines = (line.strip() for line in PRIVATE_TERMS.read_text(encoding="utf-8").splitlines())
        terms += [line for line in lines if line and not line.startswith("#")]
    return lambda text: [t for t in terms if re.search(t, text)]
