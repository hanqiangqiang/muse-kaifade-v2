# S03 认领共享状态快照：有无核查

## 结论

**无。** 现有材料里没有认领共享状态文件本身的快照副本。共享状态文件据 01_code/C02_coord.py 为 `C:\fudai-shared\state.json`（文件锁+原子写）；在下列范围内未找到该文件或其副本：

- 02_logs/ L05-L08（仅 actions/channel 日志段，无 state.json 段）
- win-logs/hourly-20261219-0736 至 -1436 共8个小时包（每包含双台 actions/alerts/channel/config/qualification/queue/room_state/status 等，无 shared/state 文件；文件名含 claim/shared/coord 者为零）
- win-logs/optimize-20261219-1006、-1206、-1406（-1406 的 bundle.tar/cfg.tar/runner.tar 内仅有各台 state/room_state.json、browse_state.json，无 fudai-shared）、stats-20261219-1500、morning-20261219
- win-logs/ 根目录 2026-12-19 各台 queue/status-now/room_state 等散文件（无 shared/claim 文件）

## 有的是什么（派生痕迹，非共享状态本身）

1. 日志里的认领动作行：L05 claim_attempt 127行 / claim_release 31行，L06 40/9，L07 103/21，L08 37/5（action=协同），另有影子轮到期、对方离线接管、yield_peer_iphone 等协同行。只能看到本机发起/释放的记录，看不到共享文件当时全量内容（对方认领、守房、过期条目等）。
2. 小时快照 status/queue 里的派生字段：queue、shadow_queue、shared_from、_claim_retry_at。以下三处为 12-19 当天仅有的 shared_from/_claim_retry_at 出现处（原文摘录，设备代号见标题）：

### 设备B status（win-logs/hourly-20261219-1336，ts=2026-12-19T13:40:12+08:00，code_ver=597ef149）shadow_queue 摘录
```json
[
 {
  "room": "陈三废姐弟19..",
  "prize": "iPhone 17 ",
  "draw": 1797658900.190133,
  "found_at": "2026-12-19T13:38:19+08:00",
  "shared_from": "shadow_unclaimed",
  "followed_known": true,
  "_claim_retry_at": 1797658755.189101,
  "shadow": true
 },
 {
  "room": "遥发服装",
  "prize": "iPhone 18 ",
  "draw": 1797659199.404567,
  "found_at": "2026-12-19T13:29:03+08:00",
  "page_kind": "target",
  "shadow": true
 },
 {
  "room": "王一楠19号",
  "prize": "iPhone 17 Pro",
  "draw": 1797659245.9206011,
  "found_at": "2026-12-19T13:34:01+08:00",
  "page_kind": "target",
  "shadow": true
 },
 {
  "room": "琦儿12月19.",
  "prize": "红米Redmi 17C",
  "draw": 1797659410.1858795,
  "found_at": "2026-12-19T13:35:54+08:00",
  "page_kind": "target",
  "shadow": true
 }
]
```

### 设备A status（win-logs/hourly-20261219-1436，ts=2026-12-19T14:39:13+08:00，code_ver=73b7a7b4）queue+shadow_queue 摘录
```json
{
 "queue": [
  {
   "room": "陈三废姐弟..",
   "prize": "iPhone 17 ",
   "draw": 1797662530.2326043,
   "found_at": "2026-12-19T14:28:17+08:00",
   "page_kind": "target"
  },
  {
   "room": "彩虹夫妇（林...",
   "prize": "红米/Redmi 14c",
   "draw": 1797662734.6389923,
   "found_at": "2026-12-19T14:30:55+08:00",
   "shared_from": "peer_takeover",
   "followed_known": true
  },
  {
   "room": "王一楠19号",
   "prize": "iPhone 17 Pro",
   "draw": 1797662866.2556167,
   "found_at": "2026-12-19T14:34:37+08:00",
   "page_kind": "target"
  },
  {
   "room": "遥发服装",
   "prize": "平板",
   "draw": 1797662928.949633,
   "found_at": "2026-12-19T14:29:08+08:00",
   "page_kind": "target"
  }
 ],
 "shadow_queue": [
  {
   "room": "彩虹夫妇（林...",
   "prize": "红米/Redmi 14c",
   "draw": 1797662734.6389923,
   "found_at": "2026-12-19T14:30:55+08:00",
   "page_kind": "target",
   "shadow": true
  }
 ]
}
```

### 设备A status（win-logs/optimize-20261219-1206，ts=2026-12-19T12:07:19+08:00，code_ver=0dc62509）queue 摘录（shared_from=user 为用户提醒轮）
```json
[
 {
  "room": "蒙安夫妇",
  "prize": "iPhone",
  "draw": 1797653366.0,
  "found_at": 1797651926.0,
  "shared_from": "user",
  "source": "user",
  "page_kind": "target",
  "followed_known": true
 },
 {
  "room": "彩虹夫妇（..",
  "prize": "福袋奖品 (免费购) 0.1万人 成功参与 ／ 09：51 后开奖 【彩虹专属】",
  "draw": 1797653699.128635,
  "found_at": "2026-12-19T12:05:08+08:00",
  "page_kind": "target"
 }
]
```

## 缺项

- `C:\fudai-shared\state.json` 任一时点快照（尤其认领释放样本 L01/L03/L04 对应时点前后）未在现有日志包内；需从家里 Windows 现场另行取（取时注意文件锁/原子写，勿在写入中途拷贝出半截）。
- 因此 S02 的「当时队列」只能据日志行重构+小时 queue 快照旁证，无逐时点队列/认领快照可直接引用。
