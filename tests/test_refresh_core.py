import unittest
from datetime import datetime, timezone
from urllib.request import Request
import xml.etree.ElementTree as ET

from scripts.refresh_core import (
    ClickTheCityFamilyFactory, EpgPwSource, FileEpgStore, OnTVTonightFactory, OnTVTonightSource,
    PhilippineDomesticFactory, RefreshOrchestrator, SourceConfig,
    build_source_registry, make_family,
)


class FakeHttp:
    def __init__(self, payload=b"<tv/>"):
        self.payload = payload
        self.calls = []

    def __call__(self, request: Request, timeout: int) -> bytes:
        self.calls.append((request.full_url, timeout))
        return self.payload


class MemoryStore:
    def __init__(self):
        self.root = ET.Element("tv")
        self.loads = 0
        self.saves = 0

    def load(self):
        self.loads += 1
        return self.root

    def save(self, root):
        self.saves += 1
        self.root = root


class RefreshCoreTests(unittest.TestCase):
    def test_factory_selects_only_compatible_family(self):
        http = FakeHttp()
        clock = lambda: datetime(2026, 1, 1, tzinfo=timezone.utc)
        epg_factory = make_family("epgpw", http, clock)
        source = epg_factory.create(SourceConfig("cinemaone", "epgpw", "492842"), http, clock)
        self.assertIsInstance(source, EpgPwSource)
        with self.assertRaises(ValueError):
            ClickTheCityFamilyFactory().create(
                SourceConfig("cinemaone", "epgpw", "492842"), http, clock
            )
        with self.assertRaises(ValueError):
            make_family("unknown", http, clock)

    def test_epgpw_dated_json_parses_start_and_converts_to_los_angeles(self):
        import json
        from datetime import date
        payload = json.dumps({
            "epg_list": [
                {"title": "He's Into Her The Moviecut Part 1", "start_date": "2026-12-01T00:00:00+00:00"}
            ]
        }).encode("utf-8")
        http = FakeHttp(payload)
        clock = lambda: datetime(2026, 1, 1, tzinfo=timezone.utc)
        source = EpgPwSource(SourceConfig("cinemaone", "epgpw", "492842"), http, clock)
        feed = source.fetch_channel_for_date(date(2026, 11, 30))
        row = feed.find("programme")
        self.assertIn("date=20261130", http.calls[0][0])
        self.assertEqual(row.get("start"), "20261130160000 -0800")
        self.assertIsNone(row.get("stop"))
        self.assertEqual(row.findtext("title"), "He's Into Her The Moviecut Part 1")

    def test_ontvtonight_factory_builds_automated_page_source(self):
        http = FakeHttp(b"<html><h5>11:00 pm</h5><h5>Show</h5></html>")
        clock = lambda: datetime(2026, 1, 1, tzinfo=timezone.utc)
        config = SourceConfig(
            "gmapinoytv_asia", "ontvtonight", "69027006",
            "https://www.ontvtonight.com/guide/listings/channel/69027006/gma-pinoy-tv-east.html",
        )
        source = OnTVTonightFactory().create(config, http, clock)
        self.assertIsInstance(source, OnTVTonightSource)
        self.assertEqual(source.config.url, config.url)
        self.assertEqual(http.calls, [])

    def test_registry_builds_one_injected_client_per_owner(self):
        http = FakeHttp()
        clock = lambda: datetime(2026, 1, 1, tzinfo=timezone.utc)

        class Owner:
            def __init__(self, channel_id, kind, source_id, url=""):
                self.channel_id, self.kind, self.source_id, self.url = channel_id, kind, source_id, url
                self.min_rows = 8

        registry = build_source_registry({
            "cinemaone": Owner("cinemaone", "epgpw", "492842"),
            "pbo": Owner("pbo", "clickthecity", "pbo", "https://example.test/pbo"),
        }, http, clock)
        self.assertEqual(set(registry), {"cinemaone", "pbo"})
        registry["cinemaone"].fetch_channel()
        self.assertEqual(http.calls[0][0], "https://epg.pw/api/epg.xml?channel_id=492842")

    def test_orchestrator_loads_and_saves_once(self):
        store = MemoryStore()
        http = FakeHttp()
        clock = lambda: datetime(2026, 1, 1, tzinfo=timezone.utc)

        class Owner:
            channel_id, kind, source_id, url, min_rows = "cinemaone", "epgpw", "492842", "", 8

        registry = build_source_registry({"cinemaone": Owner()}, http, clock)
        orchestrator = RefreshOrchestrator(store, http, clock, registry)
        calls = []
        result = orchestrator.run({
            "cinemaone": lambda root, source: calls.append((root, source))
        })
        self.assertIs(result, store.root)
        self.assertEqual((store.loads, store.saves, len(calls)), (1, 1, 1))

    def test_file_store_round_trip(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "guide.xml"
            store = FileEpgStore(path)
            root = ET.Element("tv")
            ET.SubElement(root, "channel", {"id": "test"})
            store.save(root)
            loaded = store.load()
            self.assertEqual(loaded.find("channel").get("id"), "test")


    def test_xml_text_sanitizer_removes_illegal_controls_and_keeps_whitespace(self):
        from scripts.refresh_core import sanitize_xml_text
        self.assertEqual(sanitize_xml_text("A\x00B\tC\nD\r"), "AB\tC\nD\r")

    def test_clone_element_sanitizes_illegal_xml_characters(self):
        from scripts.refresh_core import clone_element
        root = ET.Element("programme")
        ET.SubElement(root, "title").text = "Show\x00Name"
        cloned = clone_element(root)
        self.assertEqual(cloned.findtext("title"), "ShowName")

    def test_file_store_reports_malformed_local_xml_clearly(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "broken.xml"
            path.write_text("<tv><programme></tv>", encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError, "local XMLTV file.*malformed"):
                FileEpgStore(path).load()

    def test_file_store_save_sanitizes_illegal_characters(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "guide.xml"
            root = ET.Element("tv")
            ET.SubElement(root, "title").text = "A\x00B"
            store = FileEpgStore(path)
            store.save(root)
            self.assertEqual(store.load().findtext("title"), "AB")

if __name__ == "__main__":
    unittest.main()
