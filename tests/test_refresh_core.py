import unittest
from datetime import datetime, timezone
from urllib.request import Request
import xml.etree.ElementTree as ET

from scripts.refresh_core import (
    ClickTheCityFamilyFactory, FileEpgStore, OnTVTonightFactory, OnTVTonightSource, StreamingTVGuidesFactory, StreamingTVGuidesSource,
    RefreshOrchestrator, SourceConfig,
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
    def test_http_get_retries_transient_server_error_then_succeeds(self):
        from io import BytesIO
        from urllib.error import HTTPError
        from unittest.mock import patch
        from scripts.refresh_core import urllib_http_get

        error = HTTPError("https://example.test/feed", 503, "Unavailable", {}, None)
        response = BytesIO(b"verified feed")
        response.status = 200
        with patch("scripts.refresh_core.urlopen", side_effect=[error, response]) as get:
            with patch("scripts.refresh_core.sleep") as pause:
                payload = urllib_http_get(Request("https://example.test/feed"), 10)
        self.assertEqual(payload, b"verified feed")
        self.assertEqual(get.call_count, 2)
        pause.assert_called_once_with(1.0)

    def test_http_get_does_not_retry_permanent_client_error(self):
        from urllib.error import HTTPError
        from unittest.mock import patch
        from scripts.refresh_core import urllib_http_get

        error = HTTPError("https://example.test/feed", 404, "Not Found", {}, None)
        with patch("scripts.refresh_core.urlopen", side_effect=error) as get:
            with patch("scripts.refresh_core.sleep") as pause:
                with self.assertRaises(HTTPError):
                    urllib_http_get(Request("https://example.test/feed"), 10)
        get.assert_called_once()
        pause.assert_not_called()

    def test_factory_rejects_unknown_family(self):
        http = FakeHttp()
        clock = lambda: datetime(2026, 1, 1, tzinfo=timezone.utc)
        with self.assertRaises(ValueError):
            make_family("unknown", http, clock)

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

    def test_streamingtvguides_factory_builds_cinemaone_source(self):
        http = FakeHttp()
        clock = lambda: datetime(2026, 12, 9, 18, tzinfo=timezone.utc)
        config = SourceConfig(
            "cinemaone", "streamingtvguides", "CINEONE",
            "https://streamingtvguides.com/Channel/CINEONE",
        )
        source = StreamingTVGuidesFactory().create(config, http, clock)
        self.assertIsInstance(source, StreamingTVGuidesSource)
        self.assertEqual(source.config.url, config.url)
        self.assertEqual(http.calls, [])

    def test_registry_builds_one_injected_client_per_owner(self):
        http = FakeHttp()
        clock = lambda: datetime(2026, 1, 1, tzinfo=timezone.utc)

        class Owner:
            def __init__(self, channel_id, kind, source_id, url="", enabled=True):
                self.channel_id, self.kind, self.source_id, self.url = channel_id, kind, source_id, url
                self.min_rows = 8
                self.enabled = enabled

        registry = build_source_registry({
            "cinemaone": Owner("cinemaone", "retained", "no-verified-source", enabled=False),
            "pbo": Owner("pbo", "clickthecity", "pbo", "https://example.test/pbo"),
        }, http, clock)
        self.assertEqual(set(registry), {"pbo"})
        self.assertEqual(http.calls, [])

    def test_orchestrator_loads_and_saves_once(self):
        store = MemoryStore()
        http = FakeHttp()
        clock = lambda: datetime(2026, 1, 1, tzinfo=timezone.utc)

        class Owner:
            channel_id, kind, source_id, url, min_rows = "pbo", "clickthecity", "pbo", "https://example.test/pbo", 8

        registry = build_source_registry({"pbo": Owner()}, http, clock)
        orchestrator = RefreshOrchestrator(store, http, clock, registry)
        calls = []
        result = orchestrator.run({
            "pbo": lambda root, source: calls.append((root, source))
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
