import unittest
from datetime import timedelta
from unittest.mock import Mock
import xml.etree.ElementTree as ET

from scripts.refresh_core import FilmthequeNoSchedule
from scripts.update_epg import GmaPinoyTemporaryUnavailable, refresh_gma_pinoy_with_backup
from scripts.source_coverage import GMA_PINOY_RETAINED_STATUS, gma_pinoy_retention_allowed
from scripts.source_watchdog import build_report
from scripts.recover_stale_refresh import freshness_is_stale
from test_future_source_coverage import fixture, source_batch, NOW, GMA


class RetentionTests(unittest.TestCase):
    def test_replay_no_update_and_transient_timeout(self):
        root = source_batch(NOW-timedelta(minutes=15))
        original = ET.tostring(root)
        primary, backup = Mock(), Mock()
        primary.fetch_channel_for_date.side_effect = FilmthequeNoSchedule('no schedule')
        backup.fetch_feed.side_effect = TimeoutError('read timed out')
        with self.assertRaises(GmaPinoyTemporaryUnavailable):
            refresh_gma_pinoy_with_backup(root, source=primary, backup=backup, clock=lambda: NOW)
        self.assertEqual(primary.fetch_channel_for_date.call_count, 4)
        self.assertEqual(ET.tostring(root), original)
        for error in (RuntimeError('wrong channel'), ValueError('malformed schedule')):
            backup.fetch_feed.side_effect = error
            with self.assertRaises(RuntimeError) as raised:
                refresh_gma_pinoy_with_backup(root, source=primary, backup=backup, clock=lambda: NOW)
            self.assertNotIsInstance(raised.exception, GmaPinoyTemporaryUnavailable)
        primary.fetch_channel_for_date.side_effect = RuntimeError('wrong primary identity')
        backup.fetch_feed.side_effect = TimeoutError('read timed out')
        with self.assertRaises(RuntimeError) as raised:
            refresh_gma_pinoy_with_backup(root, source=primary, backup=backup, clock=lambda: NOW)
        self.assertNotIsInstance(raised.exception, GmaPinoyTemporaryUnavailable)

    def test_bounds_identity_gaps_markers_and_time(self):
        rows = source_batch(NOW-timedelta(minutes=15)).findall('programme')
        record = {'source_kind': 'epg_pw', 'source_id': '491168',
                  'last_successful_fetch_utc': (NOW-timedelta(hours=2)).isoformat()}
        self.assertTrue(gma_pinoy_retention_allowed(rows, record, NOW))
        self.assertFalse(gma_pinoy_retention_allowed(rows, {**record, 'source_id': 'wrong'}, NOW))
        self.assertFalse(gma_pinoy_retention_allowed(rows, {**record, 'last_successful_fetch_utc': (NOW-timedelta(hours=3, seconds=1)).isoformat()}, NOW))
        self.assertFalse(gma_pinoy_retention_allowed(rows, {**record, 'last_successful_fetch_utc': (NOW+timedelta(seconds=1)).isoformat()}, NOW))
        self.assertFalse(gma_pinoy_retention_allowed(rows[1:], record, NOW))
        self.assertFalse(gma_pinoy_retention_allowed(rows[:4], record, NOW))
        self.assertFalse(gma_pinoy_retention_allowed(rows[:2]+rows[3:], record, NOW))
        rows[2].find('title').text = 'Schedule information not published'
        self.assertFalse(gma_pinoy_retention_allowed(rows, record, NOW))

    def test_watchdog_distinguishes_retention_from_success_without_blocking_others(self):
        root, state = fixture()
        rec = state['channels'][GMA]
        rec.update(source_kind='epg_pw', source_id='491168', last_successful_fetch_utc=(NOW-timedelta(hours=2)).isoformat(), last_refresh_status=GMA_PINOY_RETAINED_STATUS)
        report, failed = build_report(root, state, NOW)
        self.assertFalse(failed, report)
        self.assertIn('RETAINED VERIFIED COVERAGE (not refreshed)', report)
        self.assertFalse(freshness_is_stale(state, NOW))
        rec['last_successful_fetch_utc'] = (NOW-timedelta(hours=3, seconds=1)).isoformat()
        report, failed = build_report(root, state, NOW)
        self.assertFalse(failed, report)
        self.assertIn('OPTIONAL WARNING: RETAINED COVERAGE GRACE EXPIRED', report)
        rec['last_refresh_status'] = 'incomplete'
        self.assertFalse(build_report(root, state, NOW)[1])
