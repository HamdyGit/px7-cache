#!/usr/bin/env python3
"""Match IQ board publisher (v2).

What changed vs v1
------------------
1. ONE request instead of two: a kickoff range replaces the two day= queries.
2. Narrow hot window: only rows with kickoff > now + LOCK_HOURS are re-read.
   Everything at or before that is frozen (the prediction and market lock at
   T-LOCK_HOURS), so it is carried over from the existing board.json.
3. Full rebuild every REBUILD_HOURS as a safety net (postponed matches,
   corrected scores, a row that was missed).
4. Atomic write (tmp + os.replace) and last-good retention: on any failure or
   a suspiciously small result, board.json is left untouched.
5. Skip when nothing changed: if the new payload hashes the same as the
   existing file, nothing is written and the workflow has nothing to commit.

Stale fields: every row keeps its own score_updated_at / price_observed_at, and
the snapshot keeps generated_at. The app must not label file rows "live".
"""
import hashlib
import json
import os
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

API = "https://alocufhfkozawxvielzd.supabase.co/rest/v1/miq_board_live"
# One longer read beats several short retries: the expensive case is the hot window,
# where the board query itself is slow. The workflow sets this.
READ_TIMEOUT = int(os.environ.get("MIQ_READ_TIMEOUT", "25"))
KEY = os.environ["APIKEY"]
TZ = ZoneInfo("Africa/Cairo")

LOCK_HOURS = 3        # prediction + market freeze T-3h
HORIZON_HOURS = 72    # file covers yesterday, today, tomorrow
REBUILD_HOURS = 6     # full rebuild cadence
GAP_MINUTES = int(os.environ.get("MIQ_GAP_MINUTES", "15"))  # see self-heal below
MIN_ROWS = 50         # below this, treat the read as broken
OUT = "board.json"


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def day_start_cairo(offset_days: int) -> datetime:
    d = (datetime.now(TZ) + timedelta(days=offset_days)).date()
    return datetime(d.year, d.month, d.day, tzinfo=TZ).astimezone(timezone.utc)


def fetch(kickoff_from: datetime, kickoff_to: datetime) -> list:
    params = [
        ("select", "*"),
        ("kickoff", "gte." + iso(kickoff_from)),
        ("kickoff", "lt." + iso(kickoff_to)),
        ("order", "kickoff.asc"),
        ("limit", "3000"),
    ]
    url = API + "?" + urllib.parse.urlencode(params, safe="(),.:-")
    req = urllib.request.Request(url, headers={"apikey": KEY, "accept": "application/json"})
    with urllib.request.urlopen(req, timeout=READ_TIMEOUT) as r:
        rows = json.loads(r.read())
    if not isinstance(rows, list):
        raise RuntimeError("response is not a list")
    return rows


def load_previous() -> dict:
    try:
        with open(OUT, encoding="utf-8") as f:
            snap = json.load(f)
        return {row["match_id"]: row for row in snap.get("rows", [])}
    except Exception:
        return {}


def write_atomic(payload: str) -> None:
    tmp = OUT + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(payload)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, OUT)


def main() -> int:
    started = time.time()
    now = utcnow()
    prev = load_previous()

    last_rebuild = None
    last_gen = None
    if os.path.exists(OUT):
        try:
            with open(OUT, encoding="utf-8") as f:
                snap = json.load(f)
            last_rebuild = snap.get("rebuilt_at")
            last_gen = snap.get("generated_at")
        except Exception:
            last_rebuild = None
            last_gen = None

    rebuild = True
    if prev and last_rebuild:
        try:
            age = now - datetime.fromisoformat(str(last_rebuild).replace("Z", "+00:00"))
            rebuild = age > timedelta(hours=REBUILD_HOURS)
        except Exception:
            rebuild = True

    # Self-heal after a gap. If the previous snapshot is older than GAP_MINUTES the
    # publisher was not running: on 2027-01-01 the 10:40 dispatch produced no run at all and
    # the file sat at 16m35s until someone dispatched it by hand. The first run after such a
    # gap must rebuild from scratch and write even when the content is identical, because
    # the incremental path only re-reads rows kicking off after now+LOCK_HOURS, so it cannot
    # pick up what changed while we were down, and skipping an identical write would leave
    # the app reading an old generated_at.
    gap = False
    if last_gen:
        try:
            since = now - datetime.fromisoformat(str(last_gen).replace("Z", "+00:00"))
            gap = since > timedelta(minutes=GAP_MINUTES)
        except Exception:
            gap = True
    else:
        gap = True
    if gap:
        rebuild = True

    mode = "unknown"
    try:
        if rebuild:
            rows = fetch(day_start_cairo(-1), day_start_cairo(2))
            mode = "full"
        else:
            hot_from = now + timedelta(hours=LOCK_HOURS)
            rows = fetch(hot_from, day_start_cairo(2))
            mode = "incremental"
    except Exception as exc:
        print(f"read failed ({mode}): {exc} -- board.json untouched", file=sys.stderr)
        # A read failure means the mirror did NOT update. That is a real failure, not a
        # no-op: the run must be visible, and board.json must stay exactly as it was.
        return 1

    if rebuild:
        merged = {row["match_id"]: row for row in rows}
    else:
        lock_cut = now + timedelta(hours=LOCK_HOURS)
        merged = {
            mid: row
            for mid, row in prev.items()
            if _kickoff(row) <= lock_cut
        }
        for row in rows:
            merged[row["match_id"]] = row

    keep_days = {
        (datetime.now(TZ) + timedelta(days=d)).strftime("%Y-%m-%d") for d in (-1, 0, 1)
    }
    merged = {mid: row for mid, row in merged.items() if row.get("day") in keep_days}

    if len(merged) < MIN_ROWS:
        print(f"only {len(merged)} rows -- refusing to write", file=sys.stderr)
        return 0

    ordered = sorted(merged.values(), key=lambda r: (_kickoff(r), str(r.get("match_id"))))
    body = json.dumps(ordered, ensure_ascii=False, separators=(",", ":"))
    digest = hashlib.sha256(body.encode()).hexdigest()

    if os.path.exists(OUT):
        try:
            with open(OUT, encoding="utf-8") as f:
                old = json.load(f)
            # Always write, even when the payload is identical. generated_at is the build
            # clock, and it has to mean "this snapshot was built at T from live" - otherwise
            # a quiet board (no price moves, no goals) makes the file look stale while the
            # publisher is perfectly healthy. On 2027-01-01 that produced a false alarm: the
            # 10:37 run found no change and wrote nothing, so at 10:46 the file read 16m35s
            # old and the guard fired on a system that was working.
            if old.get("hash") == digest and old.get("row_count") == len(ordered):
                print(f"unchanged: {len(ordered)} rows, hash {digest[:16]} - writing anyway")
        except Exception:
            pass

    snap = {
        "schema": 1,
        "generated_at": iso(now),
        "rebuilt_at": iso(now) if rebuild else last_rebuild,
        "days": [
            (datetime.now(TZ) + timedelta(days=d)).strftime("%Y-%m-%d")
            for d in (-1, 0, 1)
        ],
        "row_count": len(ordered),
        "hash": digest,
        "mode": mode,
        "rows": ordered,
    }
    write_atomic(json.dumps(snap, ensure_ascii=False, separators=(",", ":")))
    print(
        f"{mode}: {len(ordered)} rows, {len(body)} bytes, "
        f"hash {digest[:16]}, {time.time() - started:.2f}s, gap={gap}"
    )
    return 0


def _kickoff(row: dict) -> datetime:
    return datetime.fromisoformat(str(row["kickoff"]).replace("Z", "+00:00"))


SKIP_FIELDS = {"taken_at", "mv_row", "updated_at", "score_updated_at"}
PRED_FIELDS = {"p_home", "p_draw", "p_away", "model_version", "prediction_basis",
               "model_unavailable_reason", "model_matches_used", "model_information"}


def check() -> int:
    """Read-only: is the published board.json current with miq_board_live?

    Compares only the fields a user sees. taken_at / mv_row / updated_at /
    score_updated_at are bookkeeping and change on every refresh, so they are
    ignored.
    Exit 0 = match, 1 = diff, 2 = could not read.
    """
    prev = load_previous()
    if not prev:
        print("check: no local board.json", file=sys.stderr)
        return 2
    now = utcnow()
    lock_cut = now + timedelta(hours=LOCK_HOURS)
    try:
        rows = fetch(lock_cut, day_start_cairo(2))
    except Exception as exc:
        print(f"check: read failed: {exc}", file=sys.stderr)
        return 2
    merged = {mid: row for mid, row in prev.items() if _kickoff(row) <= lock_cut}
    for row in rows:
        merged[row["match_id"]] = row
    keep_days = {
        (datetime.now(TZ) + timedelta(days=d)).strftime("%Y-%m-%d") for d in (-1, 0, 1)
    }
    merged = {mid: row for mid, row in merged.items() if row.get("day") in keep_days}

    pred = price = other = 0
    for mid in set(merged) & set(prev):
        a, b = merged[mid], prev[mid]
        hit = None
        for k in set(a) | set(b):
            if k in SKIP_FIELDS:
                continue
            if a.get(k) != b.get(k):
                hit = k
                break
        if hit is None:
            continue
        if hit in PRED_FIELDS:
            pred += 1
        elif hit.startswith("price") or hit in ("book_count", "price_label"):
            price += 1
        else:
            other += 1
    only_live = len(set(merged) - set(prev))
    only_file = len(set(prev) - set(merged))
    total = pred + price + other + only_live + only_file
    print(f"match={'yes' if total == 0 else 'no'} rows={len(merged)} "
          f"prediction_rows_changed={pred} price_rows_changed={price} "
          f"other_rows_changed={other} only_in_live={only_live} only_in_file={only_file}")
    return 0 if total == 0 else 1


if __name__ == "__main__":
    if "--check" in sys.argv:
        sys.exit(check())
    sys.exit(main())
