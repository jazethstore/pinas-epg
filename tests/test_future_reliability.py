"""Cross-layer regression tests for archive growth, partial pages and GitHub races."""
from datetime import datetime, timedelta, timezone
import io
from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import unittest
from contextlib import redirect_stdout
from types import ModuleType
from unittest.mock import Mock, MagicMock, patch
import xml.etree.ElementTree as ET

from scripts import update_epg
from scripts.refresh_core import SourceConfig, TVPassportPageUnavailable, TVPassportSource
from scripts.watchdog_snapshot import check_latest

ROOT = Path(__file__).resolve().parents[1]
LA = update_epg.LA
NOW = datetime(2027, 1, 1, 9, 39, tzinfo=LA)


def programme(start, stop, title="Existing real programme", channel="kapatid_tv5"):
    row = ET.Element("programme", {
        "channel": channel, "start": update_epg.fmt_dt(start), "stop": update_epg.fmt_dt(stop),
    })
    ET.SubElement(row, "title").text = title
    return row


def page(hours):
    return "\n".join(
        f"{hour % 12 or 12}:00 {'AM' if hour < 12 else 'PM'}\nProgramme {hour}"
        for hour in hours
    )


class PartialTVPassportDateTests(unittest.TestCase):
    def test_unavailable_future_page_retains_earlier_verified_dates(self):
        source = Mock()
        source.fetch_day_text.side_effect = [page(range(24)), TVPassportPageUnavailable("HTTP 404")]
        root = ET.Element("tv")
        count = update_epg.refresh_tvpassport_kapatid(root, source=source, clock=lambda: NOW)
        self.assertGreaterEqual(count, 8)
        self.assertEqual(source.fetch_day_text.call_count, 2)
        # Last unbounded start never becomes a programme.
        self.assertFalse(any(r.get("start") == "20270101230000 -0800" for r in root))

    def test_current_unavailable_page_fails_closed(self):
        source = Mock()
        source.fetch_day_text.side_effect = TVPassportPageUnavailable("HTTP 503")
        root = ET.Element("tv")
        root.append(programme(NOW-timedelta(hours=1), NOW+timedelta(hours=6)))
        before = ET.tostring(root)
        with self.assertRaises(TVPassportPageUnavailable):
            update_epg.refresh_tvpassport_kapatid(root, source=source, clock=lambda: NOW)
        self.assertEqual(ET.tostring(root), before)

    def test_future_page_does_not_hide_station_or_date_mismatch(self):
        source = Mock()
        source.fetch_day_text.side_effect = [page(range(24)), RuntimeError("wrong station/date")]
        root = ET.Element("tv")
        with self.assertRaisesRegex(RuntimeError, "wrong station/date"):
            update_epg.refresh_tvpassport_kapatid(root, source=source, clock=lambda: NOW)
        self.assertEqual(len(root), 0)

    def test_short_current_page_and_unavailable_future_page_still_fail(self):
        source = Mock()
        source.fetch_day_text.side_effect = [page([9, 10, 11]), TVPassportPageUnavailable("HTTP 404")]
        root = ET.Element("tv")
        with self.assertRaises(RuntimeError):
            update_epg.refresh_tvpassport_kapatid(root, source=source, clock=lambda: NOW)
        self.assertEqual(len(root), 0)

    def test_previous_day_unavailable_only_exact_existing_prefix_can_bridge(self):
        now = NOW.replace(hour=1, minute=20)
        for delta, succeeds in ((0, True), (-1, False), (1, False)):
            with self.subTest(delta=delta):
                source = Mock()
                source.fetch_day_text.side_effect = lambda day: (
                    page(range(3, 24, 2)) if day >= now.date() else
                    (_ for _ in ()).throw(TVPassportPageUnavailable("HTTP 404"))
                )
                root = ET.Element("tv")
                old = programme(now.replace(hour=1, minute=0), now.replace(hour=3, minute=0)+timedelta(minutes=delta))
                root.append(old)
                before = ET.tostring(root)
                if succeeds:
                    self.assertGreater(update_epg.refresh_tvpassport_kapatid(root, source=source, clock=lambda: now), 8)
                    self.assertEqual(ET.tostring(old), ET.tostring(root.find("programme")))
                else:
                    with self.assertRaises(RuntimeError):
                        update_epg.refresh_tvpassport_kapatid(root, source=source, clock=lambda: now)
                    self.assertEqual(ET.tostring(root), before)

    def test_browser_availability_classification_does_not_swallow_permanent_error(self):
        for code, error in ((404, TVPassportPageUnavailable), (503, TVPassportPageUnavailable),
                            (403, RuntimeError)):
            with self.subTest(code=code):
                module = ModuleType("playwright.sync_api")
                module.TimeoutError = TimeoutError
                module.sync_playwright = MagicMock()
                provider = module.sync_playwright.return_value.__enter__.return_value
                browser = provider.chromium.launch.return_value
                browser.new_context.return_value.new_page.return_value.goto.return_value.status = code
                adapter = TVPassportSource(SourceConfig("kapatid_tv5", "tvpassport", "11379", "https://example.invalid"), Mock(), lambda: NOW)
                with patch.dict(sys.modules, {"playwright.sync_api": module}), self.assertRaises(error) as exc:
                    adapter.fetch_day_text(NOW.date())
                if code == 403:
                    self.assertNotIsInstance(exc.exception, TVPassportPageUnavailable)
                browser.close.assert_called_once()


class ArchiveGrowthTests(unittest.TestCase):
    def test_merge_parses_history_once_and_keeps_every_archived_row(self):
        root = ET.Element("tv")
        base = NOW.replace(hour=2, minute=0)
        history = [programme(base-timedelta(minutes=30*i), base-timedelta(minutes=30*(i-1)), f"History {i}")
                   for i in range(1000, 0, -1)]
        root.extend(history)
        before = [ET.tostring(r) for r in history]
        incoming = [programme(base+timedelta(minutes=30*i), base+timedelta(minutes=30*(i+1)), f"New {i}") for i in range(48)]
        with patch.object(update_epg, "parse_dt", wraps=update_epg.parse_dt) as parse:
            self.assertEqual(update_epg.merge_missing_programmes(root, "kapatid_tv5", incoming), (48, 0, 0))
            self.assertLessEqual(parse.call_count, 2*(len(history)+len(incoming)))
        self.assertEqual([ET.tostring(r) for r in list(root)[:len(history)]], before)
        with patch.object(update_epg, "parse_dt", wraps=update_epg.parse_dt) as parse, redirect_stdout(io.StringIO()) as logs:
            update_epg.audit_clickthecity_2_8am(root, "kapatid_tv5", incoming)
            self.assertLessEqual(parse.call_count, 2*(len(root)+len(incoming)))
        self.assertIn("wrong_gaps=0", logs.getvalue())

    def test_placeholder_cannot_satisfy_reconciliation_interval_check(self):
        root = ET.Element("tv")
        stop = NOW+timedelta(hours=3)
        root.append(programme(NOW, stop, "Schedule information not published"))
        source = programme(NOW, stop, "Confirmed actual programme")
        self.assertEqual(update_epg._uncovered_clickthecity_source_intervals(root, "kapatid_tv5", [source]), [(NOW, stop)])
        update_epg.merge_missing_programmes(root, "kapatid_tv5", [source])
        self.assertEqual(update_epg._uncovered_clickthecity_source_intervals(root, "kapatid_tv5", [source]), [])


class WatchdogSnapshotRaceTests(unittest.TestCase):
    def test_first_stale_snapshot_then_actual_new_snapshot_passes(self):
        git, pause = Mock(), Mock()
        reports = iter([1, 0])
        def check(path):
            result = next(reports)
            path.write_text("stale" if result else "fresh")
            return result
        with tempfile.TemporaryDirectory() as tmp:
            summary = Path(tmp) / "summary"
            with patch.dict("os.environ", {"GITHUB_STEP_SUMMARY": str(summary)}):
                self.assertEqual(check_latest(git=git, run_check=check, pause=pause), 0)
            self.assertIn("fresh", summary.read_text())
            self.assertNotIn("stale", summary.read_text())
        self.assertEqual(git.call_count, 4)
        self.assertEqual(git.call_args_list[1].args[0], ["checkout", "FETCH_HEAD", "--", "pinas_epg001.xml", "source_freshness.json"])
        pause.assert_called_once_with(30)

    def test_persistent_failure_not_suppressed(self):
        check, git, pause = Mock(return_value=1), Mock(), Mock()
        self.assertEqual(check_latest(git=git, run_check=check, pause=pause), 1)
        self.assertEqual(check.call_count, 3)
        self.assertEqual(pause.call_count, 2)

    def test_github_transport_failure_never_validates_stale_checkout(self):
        git = Mock(side_effect=subprocess.CalledProcessError(1, "git"))
        check = Mock(return_value=0)
        self.assertEqual(check_latest(git=git, run_check=check, pause=lambda _: None), 1)
        check.assert_not_called()

    def test_failed_atomic_snapshot_checkout_never_checks_mixed_files(self):
        git = Mock(side_effect=[None, subprocess.CalledProcessError(1, "git")]*3)
        check = Mock(return_value=0)
        self.assertEqual(check_latest(git=git, run_check=check, pause=lambda _: None), 1)
        check.assert_not_called()


class PublicationFailureTests(unittest.TestCase):
    def test_explicit_exit_42_only_allows_validated_partial_publication(self):
        workflow = (ROOT / ".github/workflows/daily-epg.yml").read_text()
        start = workflow.index('          if [ "$updater_status" -ne 0 ] && [ "$updater_status" -ne 42 ]; then')
        end = workflow.index("          # Validate XML even when", start)
        code = textwrap.dedent(workflow[start:end]) + "\necho candidate-eligible\n"
        for status in (0, 1, 2, 42, 124, 137):
            with self.subTest(status=status):
                result = subprocess.run(["bash", "-euo", "pipefail", "-c", f"updater_status={status}\n"+code],
                                        capture_output=True, text=True)
                self.assertEqual(result.returncode, 0 if status in (0, 42) else status)
                self.assertEqual("candidate-eligible" in result.stdout, status in (0, 42))
        self.assertLess(start, workflow.index("python scripts/validate_production_coverage.py"))
        self.assertLess(workflow.index("python scripts/validate_production_coverage.py"), workflow.index("git commit -m"))

    def test_latest_revision_is_tested_once_before_updater(self):
        workflow = (ROOT / ".github/workflows/daily-epg.yml").read_text()
        self.assertEqual(workflow.count("python -m unittest discover -s tests -v"), 1)
        self.assertLess(workflow.index('git reset --hard'), workflow.index("python -m unittest discover"))
        self.assertLess(workflow.index("python -m unittest discover"), workflow.index("python scripts/update_epg.py"))
        self.assertIn('if ! timeout 120s python scripts/clickthecity_probe.py', workflow)


class IndependentWatchdogDispatchTests(unittest.TestCase):
    def test_manual_watchdog_recovery_is_window_guarded(self):
        workflow = (ROOT / '.github/workflows/source-watchdog.yml').read_text()
        window = workflow.split('- name: Determine Los Angeles monitoring window', 1)[1].split('- name: Recover a missed', 1)[0]
        self.assertNotIn("if: github.event_name != 'workflow_dispatch'", window)
        self.assertIn('active={str(active).lower()}', window)
        recovery = workflow.split('- name: Recover a missed scheduled production refresh', 1)[1].split('- name: Explain intentionally paused monitoring', 1)[0]
        self.assertIn("github.event_name == 'workflow_dispatch'", recovery)
        self.assertIn("&& steps.refresh_window.outputs.active == 'true'", recovery)
        self.assertIn('python scripts/recover_stale_refresh.py', recovery)

class TV5SaturdaySignonTests(unittest.TestCase):
    def test_verified_saturday_0700_first_listing_with_three_hours(self):
        from scripts import update_epg as u
        from datetime import datetime, timedelta
        from zoneinfo import ZoneInfo
        from xml.etree.ElementTree import Element
        zone = ZoneInfo("Asia/Manila")
        now = datetime(2027, 1, 2, 3, 15, tzinfo=zone)
        start = now.replace(hour=7, minute=0)
        def row(begin, end):
            return Element("programme", start=u.fmt_dt(begin), stop=u.fmt_dt(end))
        rows = [row(start + timedelta(hours=i), start + timedelta(hours=i+1))
                for i in range(3)]
        u.require_future_coverage(rows, now, allow_tv5_daily_signon=True)
        with self.assertRaises(RuntimeError):
            u.require_future_coverage(rows[:2], now, allow_tv5_daily_signon=True)
        with self.assertRaises(RuntimeError):
            u.require_future_coverage([rows[0], rows[2]], now, allow_tv5_daily_signon=True)
        with self.assertRaises(RuntimeError):
            u.require_future_coverage(rows, now)
        late = [row(start + timedelta(minutes=1, hours=i),
                    start + timedelta(minutes=1, hours=i+1)) for i in range(3)]
        with self.assertRaises(RuntimeError):
            u.require_future_coverage(late, now, allow_tv5_daily_signon=True)
        sunday = [row(start + timedelta(days=1, hours=i),
                      start + timedelta(days=1, hours=i+1)) for i in range(3)]
        with self.assertRaises(RuntimeError):
            u.require_future_coverage(sunday, now + timedelta(days=1),
                                      allow_tv5_daily_signon=True)
