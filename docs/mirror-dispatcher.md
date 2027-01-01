# Who publishes board.json, and when

`board.json` in this repo is the **first paint** of the Match IQ board: the app draws it
before it reads `miq_board_live` (`MIRROR_FIRST_MS` = 1200 ms in `egyptServer.ts`).
So everything here is about the first thing a user sees, not about the live board.

## The trigger is ours, not GitHub's

`publish.yml` declares `schedule: cron "*/5 * * * *"`. **Do not rely on it.** Measured on
2027-01-01: the publish workflow has **16 scheduled runs in its whole history**
(2026-12-30 22:31Z → 2027-01-01 04:07Z), with gaps of 4h31, 7h38, 7h35, 5h29 and 4h23.
The repo is public, so this is not an Actions-minutes limit: GitHub's scheduler delays and
drops runs. The cron is a backstop only.

The real trigger is a database function:

| | |
|---|---|
| Function | `public.miq_mirror_dispatch()` (SECURITY DEFINER, plpgsql) |
| Project | Supabase `alocufhfkozawxvielzd` |
| Transport | `pg_net` (`net.http_post`) |
| Credential | the GitHub PAT in `vault.decrypted_secrets`, name **`px7_github_pat`** (contents: write on `HamdyGit/px7-cache`) |
| Dispatches | `publish.yml` **and** `freshness.yml`, ref `main`, every **2 minutes** |
| Created | 2027-01-01 00:08 EET, on the main agent's order (recorded in the function's header comment) |
| Called by | a `pg_cron` job (the DB agent's notes hold its jobid; the function name is the stable identifier) |

Evidence in the runs API, not in the YAML: both workflows fire at `:01` every 120 s with
`event=workflow_dispatch`, `actor=HamdyGit`. Two workflows on the same 2-minute clock is one
scheduler, and that scheduler is this function.

**If you stop it, the mirror goes back to 4–8 hours stale.** It is not a stray clicker.

## What the publisher does

`publish.py` reads `miq_board_live` (never the matview), covers yesterday/today/tomorrow,
re-reads only rows with `kickoff > now + 3h` (the T-3h lock), carries the rest over from the
existing file, does a full rebuild every 6 h, and **writes nothing when the payload hash is
unchanged**. That last rule matters: `generated_at` is the time the *content* last changed,
not the time the publisher last ran. An old `generated_at` is not by itself a fault.

Measured 2027-01-01: dispatch → commit = **6 s** (run 08:32:01Z → commit 08:32:07Z).

## The two guards in freshness.yml

1. **publisher alive** — the newest successful `publish.yml` run must be ≤ 10 minutes old.
   Catches a dead dispatcher or publisher.
2. **content matches live** — `python3 publish.py --check` rebuilds the payload from
   `miq_board_live` and compares the fields a user sees. `taken_at`, `mv_row` and `updated_at`
   are bookkeeping (they change on every refresh) and are ignored. Catches a publisher that
   runs but writes stale content.

The old "board.json is older than N minutes" check was removed: it measured content age, which
is legitimately large when nothing changed, and it said nothing about whether the file was
current.

## The latency chain a user sees (measured 2027-01-01)

```
prediction computed -> matview refresh (job 40, every 10 min) -> miq_board_live
   -> first paint:  board.json (publish <= 2 min + CDN 0-300 s)
   -> then the app reads miq_board_live and replaces it
```
- publish: 6 s from dispatch to commit.
- `raw.githubusercontent.com` sends `cache-control: max-age=300`, and each edge serves its own
  copy. Measured: the commit landed 08:40:07Z; at 08:41:34Z an edge served the new file (87 s
  old) while at 08:41:43Z another edge still served the previous one (**577 s old**).
  The app's first paint can therefore be up to ~5 minutes older than git. A cache-buster in
  the app's URL (`board.json?v=<minute>`) is the fix; it is an app change.
