import unittest
from datetime import datetime, timedelta
from types import SimpleNamespace
import xml.etree.ElementTree as ET
from scripts import update_epg as u

NOW = datetime(2027, 1, 2, 1, 0, tzinfo=u.LA)
START = NOW.replace(hour=6, minute=45)

def row(ch,start,stop,title):
    p=ET.Element("programme", channel=ch, start=u.fmt_dt(start), stop=u.fmt_dt(stop))
    ET.SubElement(p,"title").text=title
    return p

class CombinedFutureSplitTests(unittest.TestCase):
    def fixture(self,ch,source_id,minutes=45,second_title="Next show"):
        root=ET.Element("tv")
        old=row(ch,START,START+timedelta(minutes=75),"Earlier show")
        root.append(old)
        before=row(ch,START-timedelta(hours=1),START,"Preserved before")
        after=row(ch,START+timedelta(minutes=75),START+timedelta(hours=2),"Preserved after")
        root.extend([before,after])
        feed=ET.Element("tv")
        feed.extend([row(source_id,START,START+timedelta(minutes=minutes),"Earlier show"),
                     row(source_id,START+timedelta(minutes=minutes),START+timedelta(minutes=75),second_title)])
        return root,old,before,after,feed

    def test_exact_future_split_for_both_real_owners(self):
        for ch,src,minutes in [('gma_news_tv_410428','491164',45),('gma_life_tv_410427','491154',30)]:
            with self.subTest(ch=ch):
                root,old,before,after,feed=self.fixture(ch,src,minutes)
                result=u.refresh_allepgneedko_gma_channels(root,source=SimpleNamespace(fetch_feed=lambda:feed),clock=lambda:NOW)
                self.assertEqual(result[ch],1)
                self.assertNotIn(old,list(root))
                self.assertIn(before,list(root));self.assertIn(after,list(root))
                self.assertEqual({(p.get("start"),p.get("stop"),p.findtext("title")) for p in root if p not in [before,after]},
                  {(u.fmt_dt(START),u.fmt_dt(START+timedelta(minutes=minutes)),"Earlier show"),
                   (u.fmt_dt(START+timedelta(minutes=minutes)),u.fmt_dt(START+timedelta(minutes=75)),"Next show")})

    def test_sparse_partial_different_title_and_elapsed_evidence_preserve_old(self):
        for mode in ('sparse','partial','different_title','unicode_collision','elapsed'):
            with self.subTest(mode=mode):
                ch,src='gma_news_tv_410428','491164'
                root,old,before,after,feed=self.fixture(ch,src)
                if mode=='sparse': feed[1].set('start',u.fmt_dt(START+timedelta(minutes=46)))
                if mode=='partial': feed[1].set('stop',u.fmt_dt(START+timedelta(minutes=74)))
                if mode=='different_title':feed[0].find('title').text='Unrelated'
                if mode=='unicode_collision':
                    old.find('title').text='É';feed[0].find('title').text='À'
                now=START+timedelta(minutes=1) if mode=='elapsed' else NOW
                u.refresh_allepgneedko_gma_channels(root,source=SimpleNamespace(fetch_feed=lambda:feed),clock=lambda:now)
                self.assertIn(old,list(root))
                self.assertIn(before,list(root));self.assertIn(after,list(root))

    def test_split_is_idempotent(self):
        root,old,before,after,feed=self.fixture('gma_news_tv_410428','491164')
        u.refresh_allepgneedko_gma_channels(root,source=SimpleNamespace(fetch_feed=lambda:feed),clock=lambda:NOW)
        first=ET.tostring(root)
        u.refresh_allepgneedko_gma_channels(root,source=SimpleNamespace(fetch_feed=lambda:feed),clock=lambda:NOW)
        self.assertEqual(first,ET.tostring(root))
