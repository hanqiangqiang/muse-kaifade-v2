# 12-18 claim-release repair: search evidence (read 2026-12-19 19:37-19:38)

## What was searched
- `git log --all -i --grep=claim` and `--grep=release` on both repos
- `git log --all -S release_join_claim` and `-S _release_claim`
- branches, stash list (empty both), huawei reflog -40
- env code_ver transitions 2026-12-17..19 both phones

## Findings
1. No claim/release commit dated 2026-12-18 on either main/master line.
   Claim commits found: 2026-12-17 series (477dcef/e18e6b9 round2 claim reuse/release,
   562d484/3c0d45f round2b, 2046d8e/723218f heartbeat release-on-exception) and
   2026-12-19 17:04 batch 18467e0/dd7a95e (claim-release no-mislabel/delete-new in coord.py+runner.py).
2. The only 2026-12-18 commits touching `_release_claim` are on undeployed side branch
   `repair/huawei-incident-1218`: 3611a8a (2026-12-18 22:17:01, parent 6dfeedc) and its
   follow-up dfe9b6c on `repair/huawei-incident-1218b` (22:19:25, no claim lines).
   `git merge-base --is-ancestor 3611a8a main` = no; same for dfe9b6c and for
   5f11877 (repair/huawei-incident-1219, 2026-12-19 07:13:22, repeats the same hunk).
3. Claim hunk in 3611a8a (handle_panel): before join, `_draw = time.time() + secs` and
   `before_rounds = len(stats["rounds"])` are captured; on failure it releases only if
   no round was recorded, with the pre-join draw:
   `- _release_claim(room, time.time() + secs)` -> `+ _release_claim(room, _draw)`
   guarded by `len(stats["rounds"]) == before_rounds`.
   Full diff: diff-huawei-3611a8a-claim-release-repair-undeployed.patch
   (4 files, 480+/238-; claim hunk is one part of a larger incident repair).
4. That hunk is still NOT in main HEAD 18467e0: `git grep -n _release_claim HEAD -- runner.py`
   shows line 2514 still `_release_claim(room, time.time() + secs)` (same form at 6dfeedc L1919
   and d2a5047 L1955). The 12-19 batch fixed release mislabel/delete-new in coord.py and
   _release_claim guards, but did not take the 3611a8a pre-join-draw/before_rounds change.
5. Never loaded (env evidence): 3611a8a runner.py sha256[:8]=e69e1715; huawei env transitions
   2026-12-18 are f838d264, 56059794, 2cb54cdb, 3980917a, 449b4299 - e69e1715 absent.
   Xiaomi has no repair branch and no equivalent commit found.
