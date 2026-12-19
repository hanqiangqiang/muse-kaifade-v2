# 代码版本与 git/GitHub 提交（打包时实测）

## huawei C:\fudai\runner rc=0
b13ee9d shared code merge one logic per-device config 20261219
15d82aa night gap 01:30-03:00 standby no draw (2026-12-19 user)
26016fb gap browse comment icon fix 660,905 skip ad cards
1904c1a golden gap 15:00-20:00 pause draw, browse 3 videos/30min (2026-12-19 user)
ba07d24 prize-situation-20261219 user: period skip explicit non-target + prize change record; audit classify full-text electric-bike/Osmo/tablet, uncertain cooldown, room dedupe

## xiaomi C:\fudai-xiaomi rc=0
ea07e28 shared code merge
5dc9046 bridge OCR v6 small running version commit (2026-12-19 cleanup: was modified uncommitted, processes running it)
d388ef1 night gap 01:30-03:00 standby no draw (2026-12-19 user)
c3948f4 gap browse comment icon fix 660,905 skip ad cards
5c767c5 golden gap 15:00-20:00 pause draw, huawei browse 3 videos/30min (2026-12-19 user)

## board C:\fudai-board rc=0
28afe26 ignore history-cache.json generated cache (2026-12-19 cleanup)
41ce932 result overrides from notification check 20261219
e35bfae 历史战绩口径(2026-12-19 15:21用户): 只放确认成功且奖品读清, 奖品归一i17/i17pro/i18/iduo/华为/红米/小米
a5d4c6a 历史战绩日历+能抽直播间移左列(2026-12-19用户): 预处理history_calendar只统计已确认参加/过去日期缓存, Windows看板今日战绩历史切换按次数按奖品, valid_rooms左列手机状态卡下
aab579e board: compact valid rooms in blank area, page scrollable, preserve scroll on rerender

## github C:\fudai\github-repo rc=0
6b5663b tasks sync 20261219: optimize bodies add device-diff check + tasks sync rule
a2795ce tasks into repo 20261219: overview README first + full text per enabled cron/hook (user)
414e632 iphone code into repo 20261219: runner/watchdog/config snapshot, not proven 0 rounds paused (user approved)
0613091 temp cleanup 20261219: archive staging/probe files, commit running bridge OCR v6, all local repos clean
5a7a601 night gap 01:30-03:00 standby: runner+rules+probe sync 20261219
 M sync-20261219/project/code/board/board_poller.py
 M sync-20261219/project/scripts/fudai-probe.py
 M sync-20261219/project/unified-rules-current.md
