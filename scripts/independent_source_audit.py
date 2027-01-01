"""Read-only comparison of published XML against configured authoritative inputs."""
from datetime import datetime, timedelta, timezone
import xml.etree.ElementTree as ET
from scripts import update_epg as u
from scripts.deps import DEFAULT_REGISTRY
from scripts.refresh_core import build_source_registry, urllib_http_get

def norm(title):
    return " ".join((title or "").split()).casefold()

def signature(row):
    return (u.parse_dt(row.get("start")), u.parse_dt(row.get("stop")),
            norm(row.findtext("title")))

def compare(published, fresh, now, horizon):
    expected = [signature(r) for r in fresh if not u.is_explicit_gap_marker(r)]
    actual = [signature(r) for r in published if not u.is_explicit_gap_marker(r)]
    expected = [x for x in expected if x[0] and x[1] and x[0] < horizon and x[1] > now]
    actual = [x for x in actual if x[0] and x[1] and x[0] < horizon and x[1] > now]
    actual_set, expected_set = set(actual), set(expected)
    return expected_set & actual_set, expected_set - actual_set, actual_set - expected_set, expected

def show(row):
    return f"{row[0].astimezone(u.LA):%m-%d %H:%M}–{row[1].astimezone(u.LA):%m-%d %H:%M} PST/PDT {row[2]}"

def main():
    now = datetime.now(timezone.utc)
    horizon = now + timedelta(hours=6)
    clock = lambda: now
    sources = build_source_registry(DEFAULT_REGISTRY, urllib_http_get, clock)
    published = ET.parse("pinas_epg001.xml").getroot()
    print(f"AUDIT_WINDOW {now.isoformat()} through {horizon.isoformat()}", flush=True)
    combined = None
    complete = matches = 0
    for ch, owner in DEFAULT_REGISTRY.items():
        if not owner.required:
            continue
        fresh = ET.Element("tv")
        try:
            if owner.kind == "clickthecity":
                entries = u.clickthecity_schedule(owner.url, minimum_rows=owner.min_rows, source=sources[ch], clock=clock)
                u.reconcile_source_channel(fresh, ch, entries, source_name="ClickTheCity", clock=clock)
            elif owner.kind == "streamingtvguides":
                u.refresh_streamingtvguides_channel(fresh, channel_id=ch, source=sources[ch], clock=clock)
            elif owner.kind == "tvpassport":
                u.refresh_tvpassport_kapatid(fresh, source=sources[ch], clock=clock)
            elif owner.kind == "combined_ph":
                if combined is None:
                    combined = ET.Element("tv")
                    u.refresh_allepgneedko_gma_channels(combined, source=sources[ch], clock=clock)
                fresh = combined
            else:
                raise RuntimeError("unsupported source type")
            equal, missing, extra, expected = compare(published.findall(f"programme[@channel='{ch}']"),
                fresh.findall(f"programme[@channel='{ch}']"), now, horizon)
            if not expected:
                raise RuntimeError("no bounded source entries overlap audit window")
            complete += 1
            if not missing and not extra:
                matches += 1
            print(f"AUDIT_RESULT {ch} source={owner.kind}/{owner.source_id} exact={len(equal)} source_only={len(missing)} xml_only={len(extra)} source_rows={len(expected)}", flush=True)
            for row in sorted(missing)[:12]:
                print(f"AUDIT_SOURCE_ONLY {ch}: {show(row)}", flush=True)
            for row in sorted(extra)[:12]:
                print(f"AUDIT_XML_ONLY {ch}: {show(row)}", flush=True)
            for row in sorted(equal)[:3]:
                print(f"AUDIT_MATCH {ch}: {show(row)}", flush=True)
        except Exception as exc:
            print(f"AUDIT_UNVERIFIED {ch} {owner.kind}/{owner.source_id}: {exc}", flush=True)
    print(f"AUDIT_TOTAL checked={complete}/13 exact_channels={matches}/13", flush=True)

if __name__ == "__main__":
    main()
