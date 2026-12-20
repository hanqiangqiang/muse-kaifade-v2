# 代码版本与 git/GitHub 提交（打包时实测）

## huawei C:\fudai\runner rc=0
82ed816 gemini10points batch: explicit FreeBuds/cream non-target period skip + list_page enter-fail branch (code_ver 9828536a)
77d4e74 fix false won: result with need-verify not counted won (board preprocess+guard assertion) + period_skip biz alert suppression; code_ver 3b0bb20f
540c478 watchdog cfg utf-8-sig: BOM config (early-gap rewrite) broke cfg parse, bridge false alerts; strip BOM live config gap unchanged
431e232 merged fixes 20261220 early deploy: cross-room guard, exact claim release, outage alert relay, patrol deadline, verify proof, prize gate + log throttle (code_ver 04173a1b; merged runner 78aede61 before throttle)
bd6469f fix organize standby status heartbeat both phones (probe 2026-12-20: status stale 1381s while runner alive, queue updating every 30s; write_status each organize loop like gap branch)
 M runner.py

## xiaomi C:\fudai-xiaomi rc=0
11ab897 gemini10points batch: explicit FreeBuds/cream non-target period skip + list_page enter-fail branch (code_ver 9828536a) [xiaomi files only, unplugged, load on plug-in]
327f50a fix false won: result with need-verify not counted won (board preprocess+guard assertion) + period_skip biz alert suppression; code_ver 3b0bb20f
3b2208f watchdog cfg utf-8-sig: BOM config (early-gap rewrite) broke cfg parse, bridge false alerts; strip BOM live config gap unchanged
649781c merged fixes 20261220 early deploy: cross-room guard, exact claim release, outage alert relay, patrol deadline, verify proof, prize gate + log throttle (code_ver 04173a1b; merged runner 78aede61 before throttle) [xiaomi files only, unplugged, load on plug-in]
6609cf8 fix organize standby status heartbeat both phones (probe 2026-12-20: status stale 1381s while runner alive, queue updating every 30s; write_status each organize loop like gap branch)
 M runner/runner.py

## board C:\fudai-board rc=0
0bd98b0 board overrides 20261220 daytime
c05335a fix false won: result with need-verify not counted won (board preprocess+guard assertion) + period_skip biz alert suppression; code_ver 3b0bb20f
d8ee535 board publish guard 20261220 (gemini): validate score/overrides/shots before publish, block keeps old data
28afe26 ignore history-cache.json generated cache (2026-12-19 cleanup)
41ce932 result overrides from notification check 20261219

## github C:\fudai\github-repo rc=0
c167b1f review brief corrected main readback wording
4365a98 review 20261220 1900 four-AI brief round1
09febe6 git unify 20261220: runner 9828536a dual, board overrides, llm scripts, cloud rules/ledger/changelog; xiaomi-runner+iphone branches pushed
20581a6 V7.3 version record 2026-12-20 daytime + early deploy merged/gemini/won-fix/alert relay
e9c2a77 cloud board_poller same won fix: need-verify not won
