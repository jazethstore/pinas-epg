// Independent scheduling hint only. GitHub's production workflow remains the
// sole authority for source fetching, validation, coverage and publication.
const ROOT = "https://api.github.com/repos/jazethstore/pinas-epg";
const WORKFLOW = "/actions/workflows/daily-epg.yml";
const MINUTE = 60000;
export const EARLY_REFRESH_MINUTES = 27;
export const REQUIRED_SOURCES = Object.freeze({
  cinemaone: ["streamingtvguides", "CINEONE"],
  tfc: ["streamingtvguides", "FILPEHD"],
  kapatid_tv5: ["tvpassport", "11379"],
  pbo: ["clickthecity", "142"],
  kapamilya_channel: ["clickthecity", "184"],
  solar_flix: ["clickthecity", "137"],
  viva_cinema: ["clickthecity", "155"],
  gma: ["clickthecity", "2"],
  gtv: ["clickthecity", "143"],
  tv5: ["clickthecity", "5"],
  jeepney_tv: ["clickthecity", "179"],
  gma_news_tv_410428: ["combined_ph", "491164"],
  gma_life_tv_410427: ["combined_ph", "491154"],
});
const formatter = (timeZone) => new Intl.DateTimeFormat("en-US", {
  timeZone, hour: "2-digit", minute: "2-digit", hourCycle: "h23"
});
const la = formatter("America/Los_Angeles");
const manila = formatter("Asia/Manila");
function localMinute(at, zone) {
  const parts = Object.fromEntries(zone.formatToParts(new Date(at)).map(p => [p.type, p.value]));
  return Number(parts.hour) * 60 + Number(parts.minute);
}
export function inWindow(at) {
  const m = localMinute(at, la);
  return m >= 510 && m < 1260;
}
function offAir(at) {
  const m = localMinute(at, manila);
  return m >= 1410 || m < 330;
}
function timestamp(x) {
  if (typeof x !== "string" || !/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?(Z|[+-]\d{2}:\d{2})$/.test(x)) return NaN;
  // Date.parse can normalize impossible calendar dates; reject those explicitly.
  const [year, month, day] = x.slice(0, 10).split("-").map(Number);
  const check = new Date(Date.UTC(year, month - 1, day));
  if (check.getUTCFullYear() !== year || check.getUTCMonth() !== month - 1 || check.getUTCDate() !== day) return NaN;
  if (Number(x.slice(11, 13)) > 23) return NaN;
  return Date.parse(x);
}
export function dueChannels(ledger, now) {
  return Object.entries(REQUIRED_SOURCES).filter(([channel, [kind, id]]) => {
    const record = ledger?.channels?.[channel];
    if (!record || record.source_kind !== kind || String(record.source_id) !== id) return true;
    let checked = timestamp(record.last_successful_fetch_utc);
    const observed = timestamp(record.last_verified_off_air_utc);
    if ((channel === "gma" || channel === "gtv") && offAir(now) &&
        Number.isFinite(observed) && observed <= now && now - observed <= 180 * MINUTE &&
        offAir(observed) && (!Number.isFinite(checked) || observed > checked)) checked = observed;
    return !Number.isFinite(checked) || checked > now || now - checked >= EARLY_REFRESH_MINUTES * MINUTE;
  }).map(([channel]) => channel);
}
const ACTIVE = new Set(["queued", "in_progress", "requested", "waiting", "pending"]);
export function runBlock(runs, now) {
  if (!Array.isArray(runs)) throw new Error("Missing GitHub workflow run list");
  for (const run of runs) {
    if (!run || typeof run.status !== "string") throw new Error("Malformed GitHub workflow run");
    if (ACTIVE.has(run.status)) {
      const age = now - timestamp(run.created_at);
      if (!Number.isFinite(age) || age < 0 || age > 45 * MINUTE) return {outcome: "stalled_active_run", run_id: run.id};
      return {outcome: "active_run", run_id: run.id};
    }
    if (run.status !== "completed") throw new Error("Unknown GitHub workflow run status");
  }
  for (const run of runs) {
    if (run.event !== "workflow_dispatch") continue;
    const age = now - timestamp(run.updated_at);
    if (!Number.isFinite(age) || age < 0) throw new Error("Invalid GitHub dispatch completion time");
    const cooldown = run.conclusion === "success" ? 10 : 15;
    if (age < cooldown * MINUTE) return {outcome: "dispatch_cooldown", run_id: run.id};
  }
  return null;
}
async function request(fetcher, token, path, method = "GET", accept = "application/vnd.github+json", body) {
  // Fixed GitHub host; redirects cannot leak tokens. Do not retry an uncertain POST.
  let response;
  try {
    response = await fetcher(ROOT + path, {
      method, redirect: "error", signal: AbortSignal.timeout(10000),
      headers: {Accept: accept, Authorization: "Bearer " + token,
        "User-Agent": "pinas-epg-independent-scheduler", "X-GitHub-Api-Version": "2026-03-10",
        "Content-Type": "application/json", "Cache-Control": "no-cache"},
      ...(body === undefined ? {} : {body: JSON.stringify(body)})
    });
  } catch {
    throw new Error("GitHub " + method + " request could not be confirmed");
  }
  if (!response.ok) throw new Error("GitHub " + method + " response HTTP " + response.status);
  if (method === "POST") {
    if (![200, 201, 204].includes(response.status)) throw new Error("Unexpected dispatch response");
    if (response.status === 200) {
      let detail;
      try { detail = await response.json(); } catch { throw new Error("Dispatch response could not be confirmed"); }
      if (!Number.isSafeInteger(detail?.workflow_run_id) || detail.workflow_run_id <= 0) throw new Error("Dispatch run ID missing");
      return {outcome: "dispatch_accepted", http_status: response.status, run_id: detail.workflow_run_id};
    }
    return {outcome: "dispatch_accepted", http_status: response.status};
  }
  try { return await response.json(); } catch { throw new Error("Invalid GitHub JSON response"); }
}
export async function runScheduler(env, {fetcher = fetch, clock = Date.now} = {}) {
  const now = clock();
  if (!inWindow(now)) return {outcome: "outside_window"};
  const token = env.GITHUB_DISPATCH_TOKEN;
  if (typeof token !== "string" || !token.trim()) throw new Error("Missing GitHub dispatch secret");
  const ledger = await request(fetcher, token, "/contents/source_freshness.json?ref=main", "GET", "application/vnd.github.raw+json");
  let due = dueChannels(ledger, now);
  if (due.length === 0) return {outcome: "fresh"};
  // Check runs after the ledger; avoid dispatching another refresh if one already started.
  const jobs = await request(fetcher, token, WORKFLOW + "/runs?branch=main&per_page=30");
  const blocked = runBlock(jobs.workflow_runs, clock());
  if (blocked) return blocked;
  // A native refresh may have finished between the first ledger read and run list.
  // Re-read before dispatch so a newly verified ledger suppresses the duplicate.
  const latest = await request(fetcher, token, "/contents/source_freshness.json?ref=main", "GET", "application/vnd.github.raw+json");
  due = dueChannels(latest, clock());
  if (!due.length) return {outcome: "fresh_after_recheck"};
  // Delayed cron events may cross the 21:00 boundary; recheck actual wall time.
  if (!inWindow(clock())) return {outcome: "outside_window"};
  return {...await request(fetcher, token, WORKFLOW + "/dispatches", "POST",
    "application/vnd.github+json", {ref: "main", inputs: {recovery: "true"}}), due_channels: due};
}
export default {
  async fetch() { return new Response("Not found", {status: 404}); },
  async scheduled(controller, env) {
    const result = await runScheduler(env);
    console.log(JSON.stringify({scheduled_time: controller.scheduledTime, ...result}));
    if (result.outcome === "stalled_active_run") throw new Error("Stalled production run requires investigation");
  },
};
