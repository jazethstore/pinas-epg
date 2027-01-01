import {test} from "node:test";
import assert from "node:assert/strict";
import {execFileSync} from "node:child_process";
import {fileURLToPath} from "node:url";
import worker, {inWindow, dueChannels, runBlock, runScheduler, REQUIRED_SOURCES} from "./scheduler.mjs";
const now = Date.parse("2027-01-01T22:00:00Z");
const at = (age, base = now) => new Date(base - age * 60000).toISOString();
const ledger = (age = 0, base = now) => ({
  updated_at_utc: at(0, base),
  channels: Object.fromEntries(Object.entries(REQUIRED_SOURCES).map(([id, [kind, source]]) =>
    [id, {source_kind: kind, source_id: source, last_successful_fetch_utc: at(age, base)}]))
});
const secret = {GITHUB_DISPATCH_TOKEN: "test-secret"};
const mockResponse = (value, status = 200) => new Response(status === 204 ? null : JSON.stringify(value), {status});
function mock(calls, ...responses) {
  return async (url, opts) => {
    calls.push({url, opts});
    assert.equal(new URL(url).origin, "https://api.github.com");
    assert.equal(opts.redirect, "error");
    assert.equal(opts.headers.Authorization, "Bearer test-secret");
    if (responses.length === 0) throw new Error("Unexpected request");
    const result = responses.shift();
    if (result instanceof Error) throw result;
    return result;
  };
}
test("required source table matches authoritative Python registry", () => {
  const root = fileURLToPath(new URL("../", import.meta.url));
  const canonical = JSON.parse(execFileSync("python", ["-c", "import json; from scripts.deps import DEFAULT_REGISTRY; print(json.dumps({k:[o.kind,str(o.source_id)] for k,o in DEFAULT_REGISTRY.items() if o.required and o.enabled}))"], {cwd: root, encoding: "utf8"}));
  assert.deepEqual(REQUIRED_SOURCES, canonical);
});
for (const [season, date, opens, closes] of [["winter","2027-01-01","16:30","05:00"],["summer","2027-07-01","15:30","04:00"]]) {
  const start = Date.parse(date + "T" + opens + ":00Z");
  const end = Date.parse(date + "T" + closes + ":00Z") + 86400000;
  for (const [offset,expected] of [[-1,false],[0,true],[1,true]]) test(season+" opening boundary "+offset, () => assert.equal(inWindow(start+offset),expected));
  for (const [offset,expected] of [[-1,true],[0,false],[1,false]]) test(season+" closing boundary "+offset, () => assert.equal(inWindow(end+offset),expected));
}
for (const [age,due] of [[0,false],[26.999,false],[27,true],[35,true],[180,true],[-1,true]]) test("timestamp age "+age, () => assert.equal(dueChannels(ledger(age),now).length,due?13:0));
for (const id of Object.keys(REQUIRED_SOURCES)) {
  test(id+" stale despite fresh aggregate", () => {const l=ledger(); l.channels[id].last_successful_fetch_utc=at(27); assert.deepEqual(dueChannels(l,now),[id]);});
  test(id+" owner mismatch", () => {const l=ledger(); l.channels[id].source_id="wrong"; assert.deepEqual(dueChannels(l,now),[id]);});
  test(id+" missing", () => {const l=ledger(); delete l.channels[id]; assert.deepEqual(dueChannels(l,now),[id]);});
}
for(const bad of [null, 123, "2027-01-01T21:59:00", "2027-02-31T21:59:00Z","2027-01-01T24:00:00Z","not a date"]) test("reject invalid timestamp "+bad,()=>{const l=ledger();l.channels.pbo.last_successful_fetch_utc=bad;assert.deepEqual(dueChannels(l,now),["pbo"])});
test("optional channel never determines refresh",()=>{const l=ledger();l.channels.gmapinoytv_asia={last_successful_fetch_utc:at(999)};assert.deepEqual(dueChannels(l,now),[])});
test("explicit Manila off-air observation counts only within off-air window",()=>{
  const base=Date.parse("2027-01-01T17:00:00Z"); // 01:00 Manila
  const l=ledger(0,base);
  l.channels.gma.last_successful_fetch_utc=at(180,base);
  l.channels.gma.last_verified_off_air_utc=at(20,base);
  assert.deepEqual(dueChannels(l,base),[]);
  assert.deepEqual(dueChannels(l,base+8*60000),["gma"]);
});
test("off-air observation outside Manila window is not fresh",()=>{const base=Date.parse("2027-01-01T15:40:00Z");const l=ledger(0,base);l.channels.gma.last_successful_fetch_utc=at(180,base);l.channels.gma.last_verified_off_air_utc=at(20,base);assert.deepEqual(dueChannels(l,base),["gma"]);});
test("future off-air observation rejected",()=>{const base=Date.parse("2027-01-01T17:00:00Z");const l=ledger(0,base);l.channels.gtv.last_successful_fetch_utc=at(180,base);l.channels.gtv.last_verified_off_air_utc=at(-1,base);assert.deepEqual(dueChannels(l,base),["gtv"]);});
for(const status of ["queued","in_progress","requested","waiting","pending"]) {
  test("active "+status,()=>assert.equal(runBlock([{status,created_at:at(1),id:1}],now).outcome,"active_run"));
  test("stalled "+status,()=>assert.equal(runBlock([{status,created_at:at(46),id:1}],now).outcome,"stalled_active_run"));
}
for(const conclusion of ["success","failure","cancelled","timed_out"]) {
  const cooldown=conclusion==="success"?10:15;
  for(const [age,blocked] of [[cooldown-.01,true],[cooldown,false]]) test(conclusion+" cooldown "+age,()=>assert.equal(!!runBlock([{status:"completed",event:"workflow_dispatch",conclusion,updated_at:at(age)}],now),blocked));
}
test("no active runs / scheduled success does not block stale recovery",()=>assert.equal(runBlock([{status:"completed",event:"schedule",conclusion:"success",updated_at:at(2)}],now),null));
test("unknown run statuses fail closed",()=>assert.throws(()=>runBlock([{status:"unexpected"}],now)));
test("malformed run list fails closed",()=>assert.throws(()=>runBlock(null,now)));
test("HTTP endpoint cannot dispatch",async()=>assert.equal((await worker.fetch()).status,404));
test("outside window, no API requests or secret required",async()=>assert.deepEqual(await runScheduler({}, {clock:()=>Date.parse("2027-01-01T12:00:00Z"),fetcher:()=>assert.fail()}),{outcome:"outside_window"}));
test("missing secret fails before API",async()=>assert.rejects(runScheduler({}, {clock:()=>now,fetcher:()=>assert.fail()}),/Missing GitHub/));
test("fresh ledger does not dispatch",async()=>{const calls=[];assert.deepEqual(await runScheduler(secret,{clock:()=>now,fetcher:mock(calls,mockResponse(ledger()))}),{outcome:"fresh"});assert.equal(calls.length,1);});
for(const status of [200,201,204]) test("stale dispatch "+status,async()=>{const calls=[];const result=await runScheduler(secret,{clock:()=>now,fetcher:mock(calls,mockResponse(ledger(27)),mockResponse({workflow_runs:[]}),mockResponse(ledger(27)),mockResponse({workflow_run_id:123},status))});assert.equal(result.outcome,"dispatch_accepted");assert.equal(result.due_channels.length,13);if(status===200)assert.equal(result.run_id,123);assert.equal(calls.length,4);assert.equal(calls[3].url,"https://api.github.com/repos/jazethstore/pinas-epg/actions/workflows/daily-epg.yml/dispatches");assert.deepEqual(JSON.parse(calls[3].opts.body),{ref:"main",inputs:{recovery:"true"}});});
test("active run queues no dispatch",async()=>{const calls=[];const result=await runScheduler(secret,{clock:()=>now,fetcher:mock(calls,mockResponse(ledger(28)),mockResponse({workflow_runs:[{status:"in_progress",created_at:at(2),id:123}]}))});assert.equal(result.outcome,"active_run");assert.equal(calls.length,2);});
test("delayed invocation closes before dispatch",async()=>{const calls=[];const end=Date.parse("2027-01-02T05:00:00Z");let times=[end-5,end-1,end-1,end];const result=await runScheduler(secret,{clock:()=>times.shift(),fetcher:mock(calls,mockResponse(ledger(999,end-5)),mockResponse({workflow_runs:[]}),mockResponse(ledger(999,end-5)))});assert.equal(result.outcome,"outside_window");assert.equal(calls.length,3);});
for (const status of [401,403,404,429,500,503]) test("GitHub error "+status+" fails closed",async()=>{const calls=[];await assert.rejects(runScheduler(secret,{clock:()=>now,fetcher:mock(calls,mockResponse({},status))}),new RegExp("HTTP "+status));assert.equal(calls.length,1);});
test("ambiguous POST not retried",async()=>{const calls=[];await assert.rejects(runScheduler(secret,{clock:()=>now,fetcher:mock(calls,mockResponse(ledger(30)),mockResponse({workflow_runs:[]}),mockResponse(ledger(30)),new Error("timeout containing secret"))}),/POST request could not be confirmed/);assert.equal(calls.length,4);});
test("workflow run list errors do not dispatch",async()=>{const calls=[];await assert.rejects(runScheduler(secret,{clock:()=>now,fetcher:mock(calls,mockResponse(ledger(30)),mockResponse({},503))}),/503/);assert.equal(calls.length,2);});

test("native refresh completed between checks, no duplicate",async()=>{const calls=[];const result=await runScheduler(secret,{clock:()=>now,fetcher:mock(calls,mockResponse(ledger(30)),mockResponse({workflow_runs:[]}),mockResponse(ledger(0)))});assert.equal(result.outcome,"fresh_after_recheck");assert.equal(calls.length,3);});

test("missing dispatch run ID cannot masquerade as confirmed",async()=>{const calls=[];await assert.rejects(runScheduler(secret,{clock:()=>now,fetcher:mock(calls,mockResponse(ledger(30)),mockResponse({workflow_runs:[]}),mockResponse(ledger(30)),mockResponse({}))}),/run ID missing/);assert.equal(calls.length,4);});
