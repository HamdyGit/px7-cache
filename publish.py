import json, hashlib, os, urllib.request, datetime
from zoneinfo import ZoneInfo

API = 'https://alocufhfkozawxvielzd.supabase.co/rest/v1/miq_board_live'
KEY = os.environ['APIKEY']
TZ = ZoneInfo('Africa/Cairo')

def day(off):
    return (datetime.datetime.now(TZ) + datetime.timedelta(days=off)).strftime('%Y-%m-%d')

def get(d):
    url = API + '?select=*&day=eq.' + d + '&limit=1000'
    req = urllib.request.Request(url, headers={'apikey': KEY, 'accept': 'application/json'})
    with urllib.request.urlopen(req, timeout=25) as r:
        rows = json.loads(r.read())
    if not isinstance(rows, list):
        raise SystemExit('not a list for ' + d)
    return rows

days = [day(0), day(-1)]
merged = {}
errors = []
for d in days:
    try:
        for row in get(d):
            merged[row.get('match_id')] = row
    except Exception as e:
        errors.append(d + ': ' + str(e))

if len(errors) == len(days):
    raise SystemExit('origin down, snapshot untouched: ' + '; '.join(errors))

rows = list(merged.values())
if not rows:
    raise SystemExit('empty read, snapshot untouched')

# never overwrite a snapshot that is not older than the one we are about to write
now_dt = datetime.datetime.now(datetime.timezone.utc)
try:
    prev = json.load(open('board.json')).get('generated_at')
except Exception:
    prev = None
if prev:
    try:
        prev_dt = datetime.datetime.fromisoformat(str(prev).replace('Z', '+00:00'))
    except Exception:
        prev_dt = None
    if prev_dt is not None and prev_dt >= now_dt:
        print('skip: published snapshot', prev, 'is not older than this run')
        raise SystemExit(0)

payload = json.dumps(rows, ensure_ascii=False, separators=(',', ':'))
now = now_dt.strftime('%Y-%m-%dT%H:%M:%SZ')
snap = {
    'schema': 1,
    'generated_at': now,
    'days': days,
    'row_count': len(rows),
    'hash': hashlib.sha256(payload.encode()).hexdigest(),
    'rows': rows,
}
with open('board.json', 'w') as f:
    json.dump(snap, f, ensure_ascii=False)
print('rows', len(rows), 'hash', snap['hash'][:16], 'errors', errors)
