"""Offline property-based stress audit. Never contacts sources or writes the EPG."""
import argparse
import contextlib
import hashlib
import io
import json
import os
import random
import time
import traceback
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo
import xml.etree.ElementTree as ET

from scripts.deps import DEFAULT_REGISTRY, enabled_clickthecity_owners
from scripts.update_epg import (
    LA, fmt_dt, parse_dt, la_boundary, parse_clickthecity_json,
    parse_tvpassport_text, parse_streamingtvguides_text,
    merge_missing_programmes, require_future_coverage,
)
from scripts.source_coverage import is_explicit_gap_marker
from scripts.recover_stale_refresh import freshness_is_stale, next_refresh_is_imminent
from scripts.schedule_window import is_active_refresh_window
from scripts.validate_epg import validate_structure

UTC = timezone.utc
MANILA = ZoneInfo("Asia/Manila")
OWNERS = enabled_clickthecity_owners()
XML = Path("pinas_epg001.xml")
LEDGER = Path("source_freshness.json")


def check(ok, message):
    if not ok:
        raise AssertionError(message)


def title_row(root, channel, start, stop, title):
    row = ET.SubElement(root, "programme", {"channel": channel, "start": fmt_dt(start), "stop": fmt_dt(stop)})
    ET.SubElement(row, "title").text = title
    return row


def ctc(r):
    today = date(2024, 1, 1) + timedelta(days=r.randrange(3653))
    owner = r.choice(OWNERS)
    day_groups, expected = [], {}
    for offset in (-1, 0, 1, 2):
        day = today + timedelta(days=offset)
        starts = sorted(r.sample(range(0, 1440, 15), r.randint(2, 12)))
        items = []
        for minute in starts:
            at = datetime.combine(day, datetime.min.time(), MANILA) + timedelta(minutes=minute)
            label = f"Show {offset} {minute}"
            mode = r.randrange(8)
            values = [""] if mode == 0 else [label, label + " conflicting"] if mode == 1 else [label]
            if mode == 2:
                values += [label.upper(), ""]
            expected[at] = label.casefold() if mode not in (0,1) else None
            items.extend({"time":at.strftime("%I:%M %p"), "title":v} for v in values)
        r.shuffle(items)
        label = day.strftime("%A, %B") + f" {day.day}"
        split = r.randint(0,len(items))
        day_groups.extend(({"date":label,"sched":items[:split]}, {"date":label,"sched":items[split:]}))
    r.shuffle(day_groups)
    payload = {"status":True,"data":{"details":{"network_id":owner.source_id},"sched":day_groups}}
    result = parse_clickthecity_json(payload, expected_netid=owner.source_id, today=today)
    ordered = sorted(expected)
    oracle = [(a,b,expected[a]) for a,b in zip(ordered, ordered[1:]) if expected[a] is not None]
    check([(a,b,t.casefold()) for a,b,t in result] == oracle, f"CTC normalization differs for {owner.channel_id}, {today}")


def stamps(r):
    source = datetime(2024,1,1,tzinfo=UTC) + timedelta(minutes=r.randrange(10*366*1440))
    fixed = la_boundary(source)
    stamp = fmt_dt(fixed)
    check(parse_dt(stamp).astimezone(UTC) == source, f"XML timestamp changed instant: {stamp}")
    check(fixed.utcoffset() == source.astimezone(LA).utcoffset(), f"Wrong LA offset: {stamp}")


def passport(r):
    # No ambiguous DST clock here; UTC round-trip tested separately.
    day = date(2024,1,1)+timedelta(days=r.randrange(3653))
    mins = sorted(r.sample(range(240, 1440, 15), r.randint(4, 16)))
    lines, expected = [], []
    for n, m in enumerate(mins):
        at = datetime.combine(day, datetime.min.time(), LA)+timedelta(minutes=m)
        if n == 0:
            mode = 2
        else:
            mode = r.randrange(4)
        title = "" if mode == 0 else f"Show {n}"
        lines.extend([at.strftime("%I:%M %p"), title])
        if mode == 1:
            dup = [at.strftime("%I:%M %p"), "Kapatid TV5"]
            if r.choice([True, False]):
                lines[-2:-2] = dup
            else:
                lines.extend(dup)
        expected.append((at,title))
    actual = parse_tvpassport_text("\n".join(lines),day,generic_title="Kapatid TV5")
    check(actual == expected, f"TV Passport assigned a missing/generic title incorrectly on {day}")


def stvg(r):
    instant = datetime(2024,1,1,tzinfo=UTC)+timedelta(minutes=r.randrange(10*366*1440))
    instant = instant.replace(minute=0,second=0,microsecond=0)
    starts = [instant+timedelta(minutes=30*i) for i in range(10)]
    titles = ["" if r.randrange(4)==0 else f"Show {i}" for i in range(len(starts))]
    lines = ["Listings in UTC"]
    for at,title in zip(starts,titles):
        lines.append(at.strftime("%a, %b %d %I:%M %p")+" "+title)
    actual = parse_streamingtvguides_text("\n".join(lines),now=instant)
    oracle = [(a,b,title) for a,b,title in zip(starts,starts[1:],titles) if title]
    check([(a.astimezone(UTC),b.astimezone(UTC),t) for a,b,t,_ in actual]==oracle,
          f"STVG boundary mismatch {instant}")


def merge(r):
    # Independent minute-grid oracle for coverage and source immutability.
    root = ET.Element("tv")
    ET.SubElement(root,"channel",{"id":"pbo"})
    ET.SubElement(root,"channel",{"id":"other"})
    base=datetime(2026,1,1,tzinfo=UTC)
    at=lambda m: base+timedelta(minutes=m)
    old_intervals = [(0,r.randint(1,12)), (20,r.randint(21,35))]
    old=[title_row(root,"pbo",at(a),at(b),f"Existing {a}") for a,b in old_intervals]
    sibling=title_row(root,"other",at(0),at(60),"Sibling")
    marker=title_row(root,"pbo",at(40),at(60),"Schedule information not published")
    snapshot=[ET.tostring(x) for x in old+[sibling]]
    source_intervals=[]
    incoming=ET.Element("tv")
    for i in range(r.randint(1,12)):
        a=r.randrange(0,60); b=r.randrange(a+1,61)
        source_intervals.append((a,b)); title_row(incoming,"pbo",at(a),at(b),f"Source {i}")
    merge_missing_programmes(root,"pbo",list(incoming))
    check([ET.tostring(x) for x in old+[sibling]]==snapshot and all(x in list(root) for x in old+[sibling]),"Existing or sibling programme changed")
    expected={m for a,b in old_intervals+source_intervals for m in range(a,b)}
    observed=set()
    for row in root.findall("programme[@channel='pbo']"):
        if is_explicit_gap_marker(row):
            continue
        a=int((parse_dt(row.get("start")).astimezone(UTC)-base).total_seconds()/60)
        b=int((parse_dt(row.get("stop")).astimezone(UTC)-base).total_seconds()/60)
        check(not observed.intersection(range(a,b)), "Overlap after merge")
        observed.update(range(a,b))
    check(observed==expected, "Merge lost verified minutes or invented coverage")
    validate_structure(root)


def freshness(r):
    now=datetime(2027,1,1,12,tzinfo=UTC)
    age=r.randrange(0,2400)
    state={"channels":{k:{"source_kind":o.kind,"source_id":o.source_id,
        "last_successful_fetch_utc":(now-timedelta(seconds=age)).isoformat()} for k,o in DEFAULT_REGISTRY.items()}}
    bad=r.choice([None,None,None,"identity","missing","future"])
    if bad:
        target=r.choice([k for k,o in DEFAULT_REGISTRY.items() if o.required])
        if bad=="identity": state["channels"][target]["source_id"]="wrong"
        elif bad=="missing": del state["channels"][target]
        else: state["channels"][target]["last_successful_fetch_utc"]=(now+timedelta(seconds=1)).isoformat()
    check(freshness_is_stale(state,now)==(age>2100 or bad is not None),f"Invalid freshness decision age={age} bad={bad}")


def window(r):
    instant=datetime(2024,1,1,tzinfo=UTC)+timedelta(minutes=r.randrange(10*366*1440))
    local=instant.astimezone(LA); minute=local.hour*60+local.minute
    check(is_active_refresh_window(instant)==(510<=minute<1260), f"Refresh window wrong {local}")
    candidates=[local.replace(minute=m,second=0,microsecond=0) for m in (4,34)]
    candidates.append((local+timedelta(hours=1)).replace(minute=4,second=0,microsecond=0))
    next_tick=min(x for x in candidates if x>local)
    expected=is_active_refresh_window(next_tick) and next_tick-local<=timedelta(minutes=5)
    check(next_refresh_is_imminent(local)==expected,f"Cron prediction incorrect {local}")


def coverage(r):
    base=datetime(2026,12,30,18,tzinfo=UTC)+timedelta(seconds=r.randrange(60),microseconds=r.randrange(1_000_000))
    whole=base.replace(microsecond=0)
    root=ET.Element("tv")
    gap=r.choice([0,1,4,5,6,15])
    end=r.choice([179,180,181,240])
    title_row(root,"pbo",whole-timedelta(minutes=20),whole+timedelta(minutes=60),"First")
    title_row(root,"pbo",whole+timedelta(minutes=60+gap),whole+timedelta(minutes=end),"Second")
    expected=gap<=5 and end>=180
    try:
        require_future_coverage(list(root),base)
        actual=True
    except RuntimeError:
        actual=False
    check(expected==actual,f"Coverage gate disagrees with second-resolution oracle gap={gap} end={end}")


CASES=[ctc,stamps,passport,stvg,merge,freshness,window,coverage]


def hashes():
    return {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in (XML,LEDGER)}


def main():
    p=argparse.ArgumentParser()
    p.add_argument("--seconds",type=float,default=3600)
    p.add_argument("--seed",type=int,default=527013)
    p.add_argument("--report",default="audit-results.json")
    args=p.parse_args()
    start=time.monotonic()
    before=hashes()
    r=random.Random(args.seed)
    counts,failures=Counter(),Counter()
    samples={}
    start_utc=datetime.now(UTC).isoformat()
    deadline=start+args.seconds
    next_message=start
    iteration=0
    def snapshot():
        return {"started_utc":start_utc,"elapsed_seconds":round(time.monotonic()-start,2),
            "requested_seconds":args.seconds,"seed":args.seed,"case_counts":dict(counts),
            "failure_counts":dict(failures),"failure_samples":samples,
            "production_files_unchanged":before==hashes(),
            "production_sha256_before":before, "production_sha256_after":hashes()}
    while time.monotonic()<deadline:
        for fn in CASES:
            case_seed=r.getrandbits(64)
            try:
                with contextlib.redirect_stdout(io.StringIO()):
                    fn(random.Random(case_seed))
            except Exception as e:
                failures[fn.__name__]+=1
                sample=samples.setdefault(fn.__name__,[])
                if len(sample)<5:
                    sample.append({"case_seed":case_seed,"message":str(e),"traceback":traceback.format_exc(limit=4)})
            finally:
                counts[fn.__name__]+=1
        iteration+=1
        now=time.monotonic()
        if now>=next_message:
            report=snapshot()
            Path(args.report).write_text(json.dumps(report,indent=2)+"\n")
            print(f"elapsed={report['elapsed_seconds']:.1f}s scenarios={sum(counts.values())} failures={sum(failures.values())}",flush=True)
            next_message=now+60
        time.sleep(0.08)
    report=snapshot()
    Path(args.report).write_text(json.dumps(report,indent=2)+"\n")
    print(json.dumps(report,indent=2),flush=True)
    if failures or not report["production_files_unchanged"]:
        raise SystemExit(1)

if __name__=="__main__":
    main()
