# mirror-health: the check that runs outside our schedulers

`publish.yml` carries both guards in the same run as the write (snapshot age, and content
matches `miq_board_live`). A guard inside `publish` cannot catch a dispatcher that stops: no
run, no guard, green badge. `mirror-health` is the outside check; it never depends on our
schedulers.

| | |
|---|---|
| Function | Supabase edge function **`mirror-health`** (Deno), project `alocufhfkozawxvielzd` |
| URL | `https://alocufhfkozawxvielzd.supabase.co/functions/v1/mirror-health` |
| Caller | **UptimeRobot monitor 805235817 only** — never cron, never the app |
| `verify_jwt` | `false` (it must be callable without a key) |
| Returns | `{"state": ..., "age_minutes": N, "threshold": 15, "served_age_minutes": M}` |
| Status codes | **200** under the threshold · **503** the file is stale · **504** jsDelivr is unreadable · **500** the function could not establish the age |
| Threshold | 15 minutes — the same number as the `publish.yml` "fail if the snapshot is stale" step. Change both together |
| Reads | `board.json` and the repo's commit feed. The URLs are constants; it accepts **no** URL parameter (a public function that fetches a caller-supplied URL is an open proxy) |
| Writes | nothing. Read-only |
| Interval | 5 minutes (UptimeRobot's interval on this plan) |

## Where the age comes from

Two independent sources, and it reports the **minimum**: the file read three times
(`raw.githubusercontent.com` is CDN-cached up to 300 s), and the commit feed's newest
`board <ts>` title, which is not CDN-cached. A stale copy can only overstate the age, never
understate it, so the minimum of several readings is the honest one.

The GitHub REST API is deliberately **not** used. On 2027-01-01 it returned 403 (60 requests
per hour per IP) and the function fell back to a stale CDN copy, reporting **18 minutes** for a
file that was **80 seconds** old. A 5-minute monitor must not depend on that quota.

## The lesson: frozen is not the same as unchanged

**A file is not "frozen" when the data does not change. The difference between the two is what
decides whether an alarm is real.**

On 2027-01-01 the 12:46 EET alert said the mirror had been stuck for 16m35s. It had not. The
10:37 run **succeeded and wrote nothing** because the payload was identical to the 10:30 one;
the next real change was at 10:47. The age was measuring *time since the data last moved*, not
*time since the publisher last ran* — and with a 10-minute publish cadence, a quiet board can
legitimately hold the same age for 20+ minutes.

The fix is in `publish.py`: **it writes on every successful run**, even when the payload is
unchanged, so `generated_at` means "this snapshot was built at T from live". The gap between
"last run" and "last write" is now zero by construction, and the 15-minute threshold measures
one thing instead of two. Rehearsed locally on 2027-01-01: three consecutive runs, identical
payload (hash `9cd0621162ce7500`), `generated_at` advancing 12:21:20 → 12:21:27 → 12:21:35.

## jsDelivr is a diagnostic, not an alarm

The app reads `raw` first and jsDelivr second. jsDelivr is chronically behind — 58 minutes on
2026-12-31 22:59, 78 minutes on 2027-01-01 14:15 — because its own git mirror lags, not only its
CDN cache. A purge moves it forward (10:57 → 11:06 on 2027-01-01) but cannot make it current.
Repeated purges are throttled (`"throttled": true, "throttlingReset": 1714`), so `publish.yml`
purges once, 8 seconds after the push.

`served_age_minutes` in the 200 body reports it. **504 is reserved for jsDelivr being
unreadable**, which means the app's second source is gone. Staleness alone must not page: it
would page almost always while the app is fine.

## Monitors

- **805235817** "Match IQ mirror health (board.json age)" — HTTP on the function, 5 minutes. The guard.
- **805229929** "publish badge keyword" — **paused 2027-01-01 13:08.** A keyword monitor on an SVG
  says "there is a problem" without saying which, and a broken workflow file renders the badge
  with no status word at all.
- **805231478** "freshness badge keyword" — **paused 2027-01-01 12:26.** `freshness.yml` was deleted
  the same day; a monitor whose subject no longer exists only makes noise.

## There is no GitHub schedule

The workflow's own `cron: "*/5"` was removed on 2027-01-01. Measured 11:05Z → 12:15Z: **0 of the
14 slots due fired**, and the older `*/30` produced 16 runs in the repo's whole history. A cron
that does not fire is worse than none: it reads as a floor that is not there. Publishing is
triggered by `workflow_dispatch` from outside the repo.

## Logged surfaces

`mirror-health` and `miq-notify-send` are both `verify_jwt=false` edge functions: public HTTPS
endpoints. The 14 `http`-extension functions are a different surface (Postgres functions over
PostgREST `/rpc/`), not this one.
