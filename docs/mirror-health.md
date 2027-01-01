# mirror-health: the check that runs outside our schedulers

`publish.yml` carries both guards in the same run as the write (snapshot age, and content
matches `miq_board_live`). A guard inside `publish` cannot catch a dispatcher that stops: no
run, no guard, green badge. On 2027-01-01 that happened for real — pg_cron job 387 failed to
start at 10:00 ("job startup timeout"), so neither workflow was dispatched, and nothing fired.

`mirror-health` is the outside check. It never depends on our schedulers.

| | |
|---|---|
| Function | Supabase edge function **`mirror-health`** (Deno), project `alocufhfkozawxvielzd` |
| URL | `https://alocufhfkozawxvielzd.supabase.co/functions/v1/mirror-health` |
| Caller | **UptimeRobot monitor 805235817 only** — never cron, never the app |
| `verify_jwt` | `false` (it must be callable without a key) |
| Returns | `{"state": "ok" \| "stale" \| "unverified", "age_minutes": N, "threshold": 15}` |
| Status codes | 200 under the threshold, 500 over it, 503 when it cannot establish the age |
| Threshold | 15 minutes — the same number as the `publish.yml` "fail if the snapshot is stale" step. Change both together |
| Reads | `board.json` only. The URLs are constants; it accepts **no** URL parameter (a public function that fetches a caller-supplied URL is an open proxy) |
| Writes | nothing. Read-only |
| Interval | 5 minutes (the slowest UptimeRobot allows on this plan, so the function is not hammered) |

It reads `raw.githubusercontent.com` first and, when the age looks stale, confirms against the
GitHub commits API, because the raw CDN serves up to 300 s stale and one reading can overstate
the age. It reports the smaller of the two.

Measured 2027-01-01: `{"state":"ok","age_minutes":5.7,"threshold":15}` at 10:25:58Z (200), and
with `?threshold=0` the stale path returns 500. Both checked over real HTTP, not in code.

## Logged surfaces

`mirror-health` and `miq-notify-send` are both `verify_jwt=false` edge functions: public HTTPS
endpoints. The 14 `http`-extension functions are a different surface (Postgres functions over
PostgREST `/rpc/`), not this one.

`freshness.yml` was deleted on 2027-01-01 and its UptimeRobot monitor (805231478) was paused
the same day: a monitor whose subject no longer exists only makes noise.
