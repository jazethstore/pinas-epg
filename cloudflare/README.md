# Independent EPG refresh scheduler

A separate Cloudflare Worker, not a change to the live EPG delivery Worker.
Its five-minute UTC cron checks actual per-source verification timestamps and
requests the existing protected GitHub production workflow if any required
channel is 25 minutes old. It respects 08:30–21:00 America/Los_Angeles using
current time (DST-aware), not the nominal cron timestamp. The 35-minute
freshness policy and all existing production coverage/publish gates are
unchanged. A 25-minute trigger provides additional headroom for scheduling and execution.

Deployment (an authorized operator must complete this, and verify a real cron):
1. Create a separate Worker named `pinas-epg-scheduler`, no public route.
2. Create a fine-grained GitHub credential restricted to
   `jazethstore/pinas-epg`: Actions read/write and Contents read-only. Store
   it as the encrypted Worker secret `GITHUB_DISPATCH_TOKEN`; never commit it.
3. Deploy `scheduler.mjs` with `wrangler.toml`, enable the five-minute Cron
   Trigger, and verify a scheduled invocation in Worker logs.
4. During the refresh window, verify a stale-source invocation dispatched
   `daily-epg.yml` and the resulting production run passed freshness, coverage,
   and delivery verification. A successful dispatch alone is not proof.
5. Rotate the scoped credential before expiration. Monitor Worker invocation
   errors, stalled GitHub runs and missing successful verification. GitHub
   and Cloudflare outage/queue delays can still prevent timely completion.

A fresh ledger is not proof of publication: the Worker also checks the latest
real production run's conclusion and that the refresh, mandatory coverage,
and public Worker hash-verification steps actually succeeded. A green
overnight skip, a failed publication after the ledger commit, a newer ledger
than the verified run, or missing production gate proof triggers recovery
(subject to cooldown). The Worker checks both the ledger and active runs
again before dispatch so it will not unnecessarily start a second refresh
when native recovery is already in progress. Transient GET failures have
bounded retries; credentials, rate limits and ambiguous POSTs are not
blindly retried.

An active workflow suppresses overlap;
a recent dispatched workflow has a ten-minute success or fifteen-minute failure
cooldown; a workflow active over 45 minutes raises a visible error. No HTTP
endpoint can dispatch. GitHub errors are not disguised as success, and a
network failure during a POST does not cause blind retries. The optional GMA
Pinoy source cannot alone trigger a refresh.

When changing source ownership or required channel membership, update the
scheduler's matching identity table and redeploy. CI checks the table against
the authoritative Python registry and keeps production gate names consistent
with the Python watchdog and production workflow. The Worker is not a second publisher.

Run tests: `node --test cloudflare/scheduler.test.mjs`. The suite covers 520
source-specific freshness boundary/fault cases, real job-step verification,
recheck races, cooldowns, API errors, and daylight-saving transitions.
