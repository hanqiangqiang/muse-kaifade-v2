"""Read one device's existing actions JSONL. No runner imports or writes to state.

Offline shadow analysis (F). Usage:
  python shadow_offline.py <actions.jsonl> [more.jsonl ...] [--runner <runner.py>]
                           [--from "YYYY-MM-DD HH:MM"] [--to "YYYY-MM-DD HH:MM"]
  python shadow_offline.py <actions.jsonl> HH:MM HH:MM   # legacy; end<=start means cross-midnight
Night window example (spans two daily files):
  python shadow_offline.py actions-20261220.jsonl actions-20261221.jsonl \
      --from "2026-12-20 20:00" --to "2026-12-21 01:30"
"""
import ast, collections, datetime as dt, json, math, os, re, sys
from pathlib import Path

# Reuse only pure normalization and period definitions from the runner source
# (parsed, never imported/executed as a module).
import time, datetime  # noqa: F401  (names the extracted defs may reference)

def _runner_source(argv):
    if '--runner' in argv:
        return Path(argv[argv.index('--runner') + 1])
    if os.environ.get('SHADOW_RUNNER'):
        return Path(os.environ['SHADOW_RUNNER'])
    for cand in (Path(__file__).parent / 'base' / 'runner.py',
                 Path(r'C:\fudai\runner\runner.py')):
        if cand.exists():
            return cand
    raise SystemExit('runner.py not found; pass --runner <path>')

_argv = sys.argv[1:]
_src = _runner_source(_argv)
source = ast.parse(_src.read_bytes())
for node in source.body:
    if ((isinstance(node, ast.Assign) and getattr(node.targets[0], 'id', '') in {'ROOM_ALIAS', 'ROOM_PREFIX_ALIAS', 'PRIZE_PERIODS'})
        or (isinstance(node, ast.FunctionDef) and node.name in {'room_key', 'ocr_fix', 'prize_period'})):
        exec(compile(ast.Module([node], []), str(_src), 'exec'))

def visits(rows):
    current = None
    for row in rows:
        action = row.get('action')
        if action == '进房':
            if current: yield current
            current = dict(ts=row['ts_start'], room=row['room'], key=room_key(row['room']),
                           icon=False, panel_s=None, status='unknown')
        elif current and row.get('room') == current['room']:
            if action == '等图标':
                reason = row.get('icon_reason')
                if row.get('icon_first_seen_s') is not None or row.get('result', '').startswith('发现['):
                    current.update(icon=True, status='icon_only', reading=row['result'].split('，')[0])
                elif reason == 'list_page': current['status'] = 'list'
                elif reason == 'in_room_no_icon' and row.get('icon_complete'): current['status'] = 'complete_no_icon'
            elif action == '读奖品倒计时':
                s = row.get('countdown_s')
                if type(s) in (float, int) and math.isfinite(s) and 0 < s <= 3600:
                    current.update(panel_s=s, status='panel_countdown')
            if action in ('退房', '读奖品倒计时', '身份保护'):
                yield current
                current = None
    if current: yield current

def analyze(rows):
    counts = collections.Counter()
    for v in visits(rows):
        start, _, period = prize_period(dt.datetime.fromisoformat(v['ts']).timestamp())
        k = start, v['key']
        counts[k] = counts[k] + 1 if v['status'] == 'complete_no_icon' else 0
        yield dict(v, period=period, period_start=start, consecutive=counts[k], shadow=counts[k] >= 3)

def _parse_args(argv):
    files, frm, to, legacy = [], None, None, []
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == '--runner':
            i += 2; continue
        if a == '--from':
            frm = dt.datetime.fromisoformat(argv[i + 1]); i += 2; continue
        if a == '--to':
            to = dt.datetime.fromisoformat(argv[i + 1]); i += 2; continue
        if len(a) == 5 and a[2] == ':' and a[:2].isdigit():
            legacy.append(a); i += 1; continue
        files.append(a); i += 1
    return files, frm, to, legacy

if __name__ == '__main__':
    files, frm, to, legacy = _parse_args(_argv)
    rows = []
    for fn in files:
        with open(fn, encoding='utf-8-sig') as f:
            rows.extend(json.loads(x) for x in f if x.strip())
    rows.sort(key=lambda r: r.get('ts_start') or r.get('ts') or '')
    records = list(analyze(rows))
    if frm is not None or to is not None:
        records = [v for v in records
                   if (frm is None or dt.datetime.fromisoformat(v['ts']).replace(tzinfo=None) >= frm)
                   and (to is None or dt.datetime.fromisoformat(v['ts']).replace(tzinfo=None) < to)]
    elif len(legacy) >= 2:
        start, end = legacy[0], legacy[1]
        if end > start:
            records = [v for v in records if start <= v['ts'][11:16] < end]
        else:  # cross-midnight, e.g. 20:00 01:30
            records = [v for v in records if v['ts'][11:16] >= start or v['ts'][11:16] < end]
    print(json.dumps(dict(attempts=len(records), icons=sum(x['icon'] for x in records),
                          panels=sum(x['panel_s'] is not None for x in records),
                          categories=collections.Counter(x['status'] for x in records),
                          visits=records), ensure_ascii=False, indent=2))
