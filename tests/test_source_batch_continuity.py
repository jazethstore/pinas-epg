"""Regression coverage for the Dec 30 PBO/Kapatid failures and all CTC owners."""
import unittest
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock, patch

from scripts.deps import enabled_clickthecity_owners
from scripts.update_epg import (LA, fmt_dt, refresh_clickthecity_channel_with_coverage,
    refresh_tvpassport_kapatid, require_fresh_source_coverage)

NOW = datetime(2026, 12, 30, 9, 39, tzinfo=LA)
FIRST = NOW.replace(hour=10, minute=0)


def row(root, channel, start, stop, title='Existing verified programme'):
    obj = ET.SubElement(root, 'programme', {'channel': channel, 'start': fmt_dt(start), 'stop': fmt_dt(stop)})
    ET.SubElement(obj, 'title').text = title
    return obj


def batch(start=FIRST, count=4):
    return [(start+timedelta(hours=i), f'Fresh {i}', start+timedelta(hours=i+1)) for i in range(count)]


class ClickTheCityCurrentPrefixTests(unittest.TestCase):
    def test_all_eight_owners_accept_exact_current_prefix_and_keep_xml(self):
        for owner in enabled_clickthecity_owners():
            with self.subTest(channel=owner.channel_id):
                root = ET.Element('tv')
                existing = row(root, owner.channel_id, NOW.replace(hour=7,minute=30), FIRST)
                original = ET.tostring(existing)
                with patch('scripts.update_epg.clickthecity_schedule', return_value=batch()):
                    n = refresh_clickthecity_channel_with_coverage(root, owner.channel_id, owner.url,
                            owner.min_rows, source=object(), clock=lambda:NOW)
                self.assertEqual(n, 4)
                self.assertEqual(ET.tostring(root.find('programme')), original)

    def test_no_prefix_wrong_boundary_placeholder_and_wrong_channel_fail(self):
        for channel, stop, title in [('pbo', FIRST-timedelta(minutes=1), 'Existing'),
                ('pbo', FIRST+timedelta(minutes=1), 'Existing'),
                ('pbo', FIRST, 'Schedule information not published'),
                ('other', FIRST, 'Existing')]:
            with self.subTest(channel=channel, stop=stop, title=title):
                root=ET.Element('tv');row(root,channel,NOW-timedelta(hours=1),stop,title)
                before=ET.tostring(root)
                with patch('scripts.update_epg.clickthecity_schedule',return_value=batch()):
                    with self.assertRaises(RuntimeError):
                        refresh_clickthecity_channel_with_coverage(root,'pbo','url',source=object(),clock=lambda:NOW)
                self.assertEqual(ET.tostring(root),before)

    def test_short_or_internal_gap_in_fresh_rows_cannot_use_old_future_data(self):
        for entries in (batch(count=2), [batch()[0],batch()[2],batch()[3]]):
            root=ET.Element('tv');row(root,'pbo',NOW-timedelta(hours=1),FIRST)
            row(root,'pbo',FIRST,FIRST+timedelta(hours=5),'Retained future row')
            before=ET.tostring(root)
            with patch('scripts.update_epg.clickthecity_schedule',return_value=entries):
                with self.assertRaises(RuntimeError):
                    refresh_clickthecity_channel_with_coverage(root,'pbo','url',source=object(),clock=lambda:NOW)
            self.assertEqual(ET.tostring(root),before)


def text_for(day, hours):
    # The actual provider returns fewer starts on distant dates, including
    # consecutive long sports programmes. Starts are independently listed.
    return '\n'.join([f'TV Schedule for Kapatid TV5',f'{day:%A, %B} {day.day}', 'Your Time Zone: Pacific']+
        [line for h in hours for line in (datetime.combine(day,datetime.min.time()).replace(hour=h).strftime('%I:%M %p'),f'Confirmed programme {h}')])


class KapatidPartialPublicationTests(unittest.TestCase):
    def make_source(self, counts):
        src=Mock();today=NOW.date()
        src.fetch_day_text.side_effect=[text_for(today+timedelta(days=i),hours) for i,hours in enumerate(counts)]
        return src

    def test_partial_future_day_does_not_discard_valid_current_schedule(self):
        src=self.make_source([range(0,24,2),range(0,24,2),range(0,24,2),[0,4,8,12,16,20,23]])
        root=ET.Element('tv'); old=row(root,'kapatid_tv5',NOW.replace(hour=8,minute=0),FIRST,'Old current programme'); before=ET.tostring(old)
        count=refresh_tvpassport_kapatid(root,source=src,clock=lambda:NOW)
        self.assertGreater(count,8);self.assertEqual(src.fetch_day_text.call_count,4)
        self.assertEqual(ET.tostring(root.find('programme')),before)
        self.assertFalse(any(x.get('start')=='20270102230000 -0800' for x in root.findall('programme')))

    def test_unpublished_future_day_preserves_prior_days_without_guessing_tail(self):
        src=self.make_source([range(0,24,2),range(0,24,2),range(0,24,2),[]]);root=ET.Element('tv')
        self.assertGreater(refresh_tvpassport_kapatid(root,source=src,clock=lambda:NOW),8)
        self.assertFalse(any(x.get('start')=='20270101220000 -0800' for x in root.findall('programme')))

    def test_missing_current_coverage_and_empty_current_day_fail_closed(self):
        for hours in ([12,14,16,18,20,22],[]):
            src=self.make_source([hours,range(0,24,2),range(0,24,2),range(0,24,2)])
            root=ET.Element('tv');before=ET.tostring(root)
            with self.assertRaises(RuntimeError):refresh_tvpassport_kapatid(root,source=src,clock=lambda:NOW)
            self.assertEqual(ET.tostring(root),before)
