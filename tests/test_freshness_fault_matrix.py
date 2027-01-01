from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
import xml.etree.ElementTree as ET
from scripts.deps import DEFAULT_REGISTRY
from scripts.source_watchdog import build_report
from scripts.recover_stale_refresh import freshness_is_stale, find_active_recent_refresh, next_refresh_is_imminent
from scripts.schedule_window import is_active_refresh_window
from scripts.watchdog_snapshot import recovery_run

import unittest

def run_matrix():
    required = [key for key, owner in DEFAULT_REGISTRY.items() if owner.required and owner.enabled]
    now = datetime(2027,1,1,20,0,tzinfo=timezone.utc)
    passed, failed = [], []
    def fixture(at):
        root=ET.Element('tv')
        state={'channels':{}}
        for key, owner in DEFAULT_REGISTRY.items():
            state['channels'][key]={'source_kind':owner.kind,'source_id':owner.source_id,'last_successful_fetch_utc':at.isoformat()}
            row=ET.SubElement(root,'programme',{'channel':key,'start':(at-timedelta(hours=1)).strftime('%Y%m%d%H%M%S %z'),'stop':(at+timedelta(hours=6)).strftime('%Y%m%d%H%M%S %z')})
            ET.SubElement(row,'title').text='Actual synthetic test programme'
        return root,state

    def check(label, observed, expected):
        (passed if observed==expected else failed).append((label,observed,expected))

    # 182 cases: 13 required owners and all edges surrounding the 35-minute cutoff.
    ages=[-300,-180,-179,-1,0,1,29,60,2099,2100,2100.000001,2101,3600,10800]
    for key in required:
        for age in ages:
            root,state=fixture(now)
            state['channels'][key]['last_successful_fetch_utc']=(now-timedelta(seconds=age)).isoformat()
            expected=not 0<=age<=2100
            check(f'fetch age {key} {age}s', (freshness_is_stale(state,now),build_report(root,state,now)[1]),(expected,expected))

    # 117 cases: per-channel identity and corrupted/missing ledger records.
    for key in required:
        for kind in ['missing','null_record','str_record','missing_stamp','null_stamp','invalid_stamp','naive_stamp','wrong_source_id','wrong_source_kind']:
            root,state=fixture(now); record=state['channels'][key]
            if kind=='missing': del state['channels'][key]
            elif kind=='null_record': state['channels'][key]=None
            elif kind=='str_record': state['channels'][key]='corrupt'
            elif kind=='missing_stamp': del record['last_successful_fetch_utc']
            elif kind=='null_stamp': record['last_successful_fetch_utc']=None
            elif kind=='invalid_stamp': record['last_successful_fetch_utc']='not a datetime'
            elif kind=='naive_stamp': record['last_successful_fetch_utc']='2027-01-01T20:00:00'
            elif kind=='wrong_source_id': record['source_id']='wrong-id'
            elif kind=='wrong_source_kind': record['source_kind']='wrong-kind'
            check(f'ledger {key} {kind}',(freshness_is_stale(state,now),build_report(root,state,now)[1]),(True,True))

    # 48 cases: GMA / GTV verified off-air recency, including both ends of off-air.
    for key in ['gma','gtv']:
        for at in [datetime(2027,1,1,17,30,tzinfo=timezone.utc),datetime(2027,1,1,21,29,tzinfo=timezone.utc)]:
            for age in [-1,0,1,60,2099,2100,2100.000001,2101,2700,3600,7200,10800]:
                root,state=fixture(at)
                r=state['channels'][key]; r.pop('last_successful_fetch_utc')
                r['last_verified_off_air_utc']=(at-timedelta(seconds=age)).isoformat()
                root.remove(root.find(f"programme[@channel='{key}']"))
                expected=not 0<=age<=2100
                check(f'offair {key} at {at.isoformat()} age {age}',(freshness_is_stale(state,at),build_report(root,state,at)[1]),(expected,expected))

    # 100 cases: LA refresh boundaries across 25 time zones, including DST and rollover.
    zones=['UTC','America/Los_Angeles','Asia/Manila','America/New_York','Europe/Zagreb','Pacific/Auckland','Asia/Kathmandu','America/Phoenix','Pacific/Honolulu','Europe/London','America/St_Johns','Australia/Lord_Howe','Pacific/Chatham','Asia/Kolkata','Africa/Johannesburg','America/Sao_Paulo','Europe/Dublin','Australia/Perth','Pacific/Kiritimati','Pacific/Pago_Pago','Asia/Tokyo','Asia/Dubai','America/Anchorage','Asia/Tehran','Europe/Berlin']
    LA=ZoneInfo('America/Los_Angeles')
    dates=[(2027,1,1),(2027,3,14),(2027,11,7),(2027,12,31)]
    for i,z in enumerate(zones):
        for hour,minute,second,expected in [(8,29,59,False),(8,30,0,True),(20,59,59,True),(21,0,0,False)]:
            local=datetime(*dates[i%4],hour,minute,second,tzinfo=LA)
            check(f'LA window {z} {local.isoformat()}',is_active_refresh_window(local.astimezone(ZoneInfo(z))),expected)

    # 48 cases: active run deduplication at the 45-minute boundary.
    active={'queued','in_progress','requested','waiting','pending'}
    for status in sorted(active|{'completed','cancelled','unknown'}):
        for age in [-1,0,1,2699,2700,2701]:
            run={'id':1,'created_at':(now-timedelta(seconds=age)).isoformat(),'status':status}
            check(f'active run {status} age {age}',find_active_recent_refresh([run],now) is not None,status in active and 0<=age<=2700)

    # 5 cases: recovery cannot accept an old run, wrong event or different target ID.
    base={'id':1,'created_at':now.isoformat(),'status':'completed','event':'workflow_dispatch'}
    target={'after':now.isoformat(),'event':'workflow_dispatch'}
    check('recovery exact newly dispatched run',recovery_run(target,[base])==base,True)
    check('recovery older run denied',recovery_run(target,[{**base,'created_at':(now-timedelta(seconds=1)).isoformat()}]) is None,True)
    check('recovery wrong event denied',recovery_run(target,[{**base,'event':'schedule'}]) is None,True)
    check('recovery wrong id denied',recovery_run({'run_id':2},[base]) is None,True)
    check('recovery exact id matched',recovery_run({'run_id':1},[base])==base,True)
    return passed, failed


class FreshnessFaultMatrixTests(unittest.TestCase):
    def test_500_independent_future_risk_scenarios(self):
        passed, failed = run_matrix()
        self.assertEqual(len(passed) + len(failed), 500)
        self.assertEqual(failed, [], f"{len(failed)} / 500 cross-layer boundary scenarios failed")
