> ⚠️ 已过期作废（2026-12-19核查标注）：本文为早期口径，不执行。现行规则见 sync-20261219/project/unified-rules-current.md，在跑代码见 sync-20261219/project/code/。

# Douyin lucky bag drawing

Goal ID: goal_5e9a567ed89a
Goal slug: douyin-lucky-bag-drawing

## Description
Drawing Douyin lucky bags from the user's 31-account follow watchlist, prioritizing iPhone prizes of any model and skipping bags that require watch time. Web and Mac clients cannot display bag countdowns, and emulator use carries device-fingerprint risk, so statistics and drawing must run on a spare Android phone via Tailscale ADB. The workflow records prize, countdown, conditions and historical draw rhythm to prioritize the soonest iPhone draws, browsing short videos during long gaps.
