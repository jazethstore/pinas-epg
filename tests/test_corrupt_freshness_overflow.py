import json
import os
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
import xml.etree.ElementTree as ET

from scripts import update_epg as u
from scripts.deps import DEFAULT_REGISTRY
from scripts.recover_stale_refresh import coverage_is_stale

NOW = datetime(2027, 1, 2, 17, tzinfo=timezone.utc)
INVALID = ("0001-01-01T00:00:00+23:00", "9999-12-31T23:59:59-23:00")

def fixture():
    root = ET.Element("tv")
    state = {"channels": {}}
    for key, owner in DEFAULT_REGISTRY.items():
        ET.SubElement(root, "channel", id=key)
        row = ET.SubElement(root, "programme", channel=key,
                           start=u.fmt_dt(NOW-timedelta(hours=1)),
                           stop=u.fmt_dt(NOW+timedelta(hours=4)))
        ET.SubElement(row, "title").text = "Verified fixture"
        state["channels"][key] = {
            "source_kind": owner.kind, "source_id": owner.source_id,
            "last_successful_fetch_utc": NOW.isoformat(),
        }
    return root, state

class CorruptFreshnessOverflowTests(unittest.TestCase):
    def test_bad_fetch_or_failure_timestamp_never_crashes_coverage_check(self):
        for field in ("last_successful_fetch_utc", "last_refresh_failure_utc"):
            for value in INVALID:
                with self.subTest(field=field, value=value):
                    root, state = fixture()
                    state["channels"]["pbo"].update(last_refresh_status="incomplete",
                        last_refresh_failure_utc=NOW.isoformat())
                    state["channels"]["pbo"][field] = value
                    self.assertFalse(coverage_is_stale(root, state, NOW))
                    root.find("programme[@channel='pbo']").set("stop", u.fmt_dt(NOW+timedelta(minutes=30)))
                    self.assertTrue(coverage_is_stale(root, state, NOW))

    def test_corrupt_failed_owner_timestamp_keeps_sibling_update_exit_path(self):
        root, state = fixture()
        state["channels"]["pbo"]["last_successful_fetch_utc"] = INVALID[0]
        sources = {key: Mock() for key in DEFAULT_REGISTRY}
        sources["gmapinoytv_asia"].fetch_feed.side_effect = RuntimeError("optional unavailable")
        def ctc(_root, channel_id, *_args, **_kwargs):
            if channel_id == "pbo":
                raise RuntimeError("required source unavailable")
            return 1
        cwd = os.getcwd()
        with TemporaryDirectory() as tmp:
            try:
                os.chdir(tmp)
                ET.ElementTree(root).write("pinas_epg001.xml")
                Path("source_freshness.json").write_text(json.dumps(state))
                with patch.multiple(u, utc_clock=lambda:NOW, sleep=lambda _:None,
                    build_source_registry=Mock(return_value=sources),
                    refresh_clickthecity_channel_with_coverage=ctc,
                    refresh_streamingtvguides_cinemaone=Mock(return_value=1),
                    refresh_streamingtvguides_channel=Mock(return_value=1),
                    refresh_tvpassport_kapatid=Mock(return_value=1),
                    refresh_allepgneedko_gma_channels=Mock(return_value={"gma_news_tv_410428":1,"gma_life_tv_410427":1})):
                    with self.assertRaises(u.RequiredSourceRefreshError):
                        u.main()
                result=json.loads(Path("source_freshness.json").read_text())["channels"]
                self.assertEqual(result["pbo"]["last_successful_fetch_utc"], INVALID[0])
                self.assertEqual(result["pbo"]["last_refresh_status"], "incomplete")
                self.assertEqual(result["cinemaone"]["last_successful_fetch_utc"], NOW.isoformat())
                self.assertEqual(result["gmapinoytv_asia"]["last_refresh_status"], "optional_source_unavailable")
            finally:
                os.chdir(cwd)
