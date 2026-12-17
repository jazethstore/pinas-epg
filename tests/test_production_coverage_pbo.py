from datetime import datetime, timezone
import xml.etree.ElementTree as ET

import pytest

from scripts import validate_production_coverage as production


def _pbo_root(first_start):
    root = ET.Element("tv")
    # Three hours of consecutive, real programme intervals from the source's
    # first listing. XMLTV timestamps are Pacific local time.
    starts = [first_start, "20261217103000 -0800", "20261217113000 -0800"]
    stops = ["20261217103000 -0800", "20261217113000 -0800", "20261217123000 -0800"]
    for index, (start, stop) in enumerate(zip(starts, stops)):
        ET.SubElement(
            root,
            "programme",
            {"channel": "pbo", "start": start, "stop": stop},
        )
    return root


def test_production_policy_enables_only_verified_pbo_daily_signon():
    assert production.POLICY["pbo"] == {"allow_pbo_daily_signon": True}


def test_final_production_gate_accepts_exact_0130_manila_pbo_signon(monkeypatch):
    monkeypatch.setattr(production, "POLICY", {"pbo": production.POLICY["pbo"]})
    # 09:00 Los Angeles on Dec 17 is 01:00 Manila on Dec 18.
    now = datetime(2026, 12, 17, 17, 0, tzinfo=timezone.utc)
    production.validate(_pbo_root("20261217093000 -0800"), now=now)


def test_final_production_gate_rejects_non_0130_pbo_first_listing(monkeypatch):
    monkeypatch.setattr(production, "POLICY", {"pbo": production.POLICY["pbo"]})
    now = datetime(2026, 12, 17, 17, 0, tzinfo=timezone.utc)
    with pytest.raises(RuntimeError, match="7-minute gap"):
        production.validate(_pbo_root("20261217093700 -0800"), now=now)
