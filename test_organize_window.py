# -*- coding: utf-8 -*-
"""Offline boundary test for 03:00-08:00 organize window (2026-12-19 user rule).
Extracts the real gate functions from runner/watchdog source via ast and execs
them with stubs - no phone, no runner/watchdog process is started."""
import ast, datetime, json, os, sys, time
sys.stdout.reconfigure(encoding='utf-8')
HERE = os.path.dirname(os.path.abspath(__file__))

def extract(path, names, env):
    tree = ast.parse(open(path, encoding='utf-8').read())
    nodes = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in names]
    assert {n.name for n in nodes} == set(names), (path, [n.name for n in nodes])
    exec(compile(ast.Module(body=nodes, type_ignores=[]), path, 'exec'), env)
    return env

def dt(h, m): return datetime.datetime(2026, 12, 19, h, m)
NOW = dt(3, 0).timestamp()
future = {'draw_epoch': NOW + 180}
past = {'draw_epoch': NOW - 60}
cases = [
    ('02:59 can draw', dict(dt=dt(2, 59)), 'allow'),
    ('03:00 stop new rounds', dict(dt=dt(3, 0)), 'organize_wait'),
    ('03:00 guard cross 03:00 finish', dict(dt=dt(3, 0), guard=future), 'guard_finish'),
    ('03:00 possibly-joined finish', dict(dt=dt(3, 0), pj=future), 'guard_finish'),
    ('03:00 expired guard does not allow', dict(dt=dt(3, 0), guard=past, pj=past), 'organize_wait'),
    ('07:59 still organize', dict(dt=dt(7, 59)), 'organize_wait'),
    ('08:00 resume', dict(dt=dt(8, 0)), 'allow'),
    ('00:30 can draw', dict(dt=dt(0, 30)), 'allow'),
    ('23:59 can draw', dict(dt=dt(23, 59)), 'allow'),
    ('15:00 can draw', dict(dt=dt(15, 0)), 'allow'),
]

def check_runner(path):
    env = {'time': time, 'CFG': {'organize_start': '03:00', 'organize_end': '08:00', 'gap_start': '15:00', 'gap_end': '20:00'},
           'now_dt': lambda: datetime.datetime.now().astimezone()}
    extract(path, ['_hhmm_min', 'in_organize_window', 'organize_gate'], env)
    for label, kw, want in cases:
        got = env['organize_gate'](now_epoch=NOW, **kw)
        assert got == want, f'{path} {label}: got {got} want {want}'
        print(f'PASS {os.path.basename(os.path.dirname(path))}/{os.path.basename(path)} {label} -> {got}')
    # config-driven window
    assert env['organize_gate'](dt=dt(4, 0), cfg={'organize_start': '03:00', 'organize_end': '08:00', 'gap_start': '15:00', 'gap_end': '20:00'}, now_epoch=NOW) == 'organize_wait'
    print('PASS config window 03:00-08:00 honored')

def check_watchdog(path):
    env = {'time': time, 'datetime': datetime, 'json': json, 'os': os,
           'STATE_DIR': os.path.join(HERE, 'state'),
           'cfg': lambda: {'organize_start': '03:00', 'organize_end': '08:00', 'gap_start': '15:00', 'gap_end': '20:00',
                           'night_gap_start': '01:30', 'night_gap_end': '03:00', 'gap_browse': True},
           'guarding': lambda: False}
    extract(path, ['_hhmm_min', 'in_organize_window', 'in_gap_window', 'in_night_gap_window', '_pj_future', 'organize_blocks_resume', 'in_active_window'], env)
    assert env['in_organize_window'](dt(2, 59)) is False
    assert env['in_organize_window'](dt(3, 0)) is True
    assert env['in_organize_window'](dt(7, 59)) is True
    assert env['in_organize_window'](dt(8, 0)) is False
    assert env['in_active_window'](now=dt(3, 30)) is False
    assert env['in_active_window'](now=dt(3, 30), guard=True) is True
    assert env['in_active_window'](now=dt(8, 0)) is True
    # 2026-12-19用户: 01:30-03:00待命正常, watchdog不告警不拉起抽奖; 15:00-20:00/03:00-08:00判定齐全
    for (h, m), want_active in [((1, 29), True), ((1, 30), False), ((2, 59), False), ((3, 0), False),
                                ((7, 59), False), ((8, 0), True), ((14, 59), True), ((15, 0), False),
                                ((19, 59), False), ((20, 0), True), ((0, 30), True)]:
        assert env['in_active_window'](now=dt(h, m)) is want_active, (h, m, want_active)
    assert env['in_night_gap_window'](dt(1, 29)) is False
    assert env['in_night_gap_window'](dt(1, 30)) is True
    assert env['in_night_gap_window'](dt(2, 59)) is True
    assert env['in_night_gap_window'](dt(3, 0)) is False
    assert env['in_active_window'](now=dt(2, 0), guard=True) is True  # 守房收尾例外
    # browse设备(华为)待命窗真死仍可拉起待命; 非browse(小米)待命窗不拉起, 整理窗双台都不拉起
    assert env['organize_blocks_resume'](now=dt(2, 0)) is False
    assert env['organize_blocks_resume'](now=dt(16, 0)) is False
    assert env['organize_blocks_resume'](now=dt(4, 0)) is True
    env['cfg'] = lambda: {'organize_start': '03:00', 'organize_end': '08:00', 'gap_start': '15:00', 'gap_end': '20:00',
                          'night_gap_start': '01:30', 'night_gap_end': '03:00', 'gap_browse': False}
    assert env['organize_blocks_resume'](now=dt(2, 0)) is True
    assert env['organize_blocks_resume'](now=dt(16, 0)) is True
    assert env['organize_blocks_resume'](now=dt(4, 0)) is True
    assert env['organize_blocks_resume'](now=dt(10, 0)) is False
    print(f'PASS watchdog {path} organize/gap/night-gap standby blocks active, guard excepted, dead-resume per device')

if __name__ == '__main__':
    # android repos: test file lives in runner/; iphone repo: test file in repo root
    if os.path.exists(os.path.join(HERE, 'runner.py')) and not os.path.exists(os.path.join(HERE, 'runner', 'iphone_runner.py')):
        check_runner(os.path.join(HERE, 'runner.py'))
        check_watchdog(os.path.join(HERE, 'watchdog.py'))
        cfg = json.load(open(os.path.join(HERE, 'config.json'), encoding='utf-8'))
    else:
        check_runner(os.path.join(HERE, 'runner', 'iphone_runner.py'))
        cfg = json.load(open(os.path.join(HERE, 'config.json'), encoding='utf-8'))
        env = {'time': time, 'datetime': datetime, 'json': json, 'os': os, 'BASE': HERE}
        extract(os.path.join(HERE, 'watchdog.py'), ['in_organize_window'], env)
        assert env['in_organize_window'](dt(2, 59)) is False
        assert env['in_organize_window'](dt(3, 0)) is True
        assert env['in_organize_window'](dt(7, 59)) is True
        assert env['in_organize_window'](dt(8, 0)) is False
        print('PASS iphone watchdog organize window from config')
    assert cfg['organize_start'] == '03:00' and cfg['organize_end'] == '08:00', cfg
    assert cfg['all_prizes'] is False and cfg['icon_wait_extend_s'] == 0
    assert cfg['icon_wait_s'] == 30 and 'focus_rooms' not in cfg and 'icon_wait_focus_s' not in cfg and 'icon_wait_trio_s' not in cfg
    print('PASS config readback organize 03:00-08:00, all_prizes=false, icon_wait unified 30 extend 0, return/join =',
          cfg['return_lead_s'], '/', cfg['join_at_s'])
    print('ALL_ORGANIZE_TESTS_PASS')

