#!/usr/bin/env python3
"""福袋脚本探活：只读查 Windows 双台信号，异常才 wake agent。
输出一行：WAKE\t<reason>\t<json payload> 或 SILENT\t<reason>\t<json>
状态文件记异常指纹去重：持续异常不重复叫醒，超30分钟升级再叫一次，
异常消失清指纹。测试开关：state 目录放 fudai-probe.force 文件，
live run 时模拟异常叫醒一次并自动删开关（dry run 不触发）。
"""
import base64, datetime, json, os, subprocess, sys, time

TZ = datetime.timezone(datetime.timedelta(hours=8))
STATE_DIR = os.environ.get("HATCH_HOOK_STATE_DIR", os.path.expanduser("~/hooks/state"))
STATE_FILE = os.path.join(STATE_DIR, "fudai-probe.state.json")
FORCE_FILE = os.path.join(STATE_DIR, "fudai-probe.force")
DRY = os.environ.get("HATCH_HOOK_DRY_RUN", "0") == "1"
SSH = ["ssh", "-i", "/home/hatch/.ssh/id_ed25519", "-p", "15564",
       "-o", "ConnectTimeout=8", "-o", "BatchMode=yes",
       "-o", "ServerAliveInterval=5", "-o", "ServerAliveCountMax=2",
       "18501@127.0.0.1"]

PS = r"""
[Console]::OutputEncoding=[Text.Encoding]::UTF8
$today=Get-Date -Format yyyyMMdd
foreach($pair in @(@('huawei','C:\fudai'),@('xiaomi','C:\fudai-xiaomi'))){
  $k=$pair[0]; $r=$pair[1]
  foreach($f in @("logs\actions-$today.jsonl","state\status-now.json","state\gap_browse_state.json")){
    $p=Join-Path $r $f
    if(Test-Path $p){$i=Get-Item $p; Write-Output ("FILE $k $f "+$i.LastWriteTime.ToString('yyyy-MM-ddTHH:mm:ss'))}
    else{Write-Output "FILE $k $f missing"}
  }
  $s=Join-Path $r 'state\status-now.json'
  if(Test-Path $s){$j=Get-Content $s -Raw -Encoding UTF8 | ConvertFrom-Json
    $g=if($null -eq $j.guard){'null'}else{'guard'}
    Write-Output ("STATUS $k ts="+$j.ts+" guard="+$g+" doing="+$j.doing)}
  Get-ChildItem (Join-Path $r 'state') -Filter '*stop*' -ErrorAction SilentlyContinue |
    ForEach-Object { Write-Output ("STOP $k "+$_.Name+" "+$_.LastWriteTime.ToString('yyyy-MM-ddTHH:mm:ss')) }
  foreach($n in 'adb_outage','escalation'){
    $p=Join-Path $r "state\$n.json"
    if(Test-Path $p){try{
      $j=Get-Content $p -Raw -Encoding UTF8 | ConvertFrom-Json -ErrorAction Stop
      Write-Output ("EVENT $k "+($j|ConvertTo-Json -Compress -Depth 8))
    }catch{}}
  }
  foreach($day in @($today,(Get-Date).AddDays(-1).ToString('yyyyMMdd'))){
    $p=Join-Path $r "logs\alerts-$day.jsonl"
    if(Test-Path $p){Get-Content $p -Tail 200 -Encoding UTF8 | ForEach-Object {
      if($_ -match '"incident_id"|"escalate"\s*:\s*true'){Write-Output ("EVENT $k "+$_)}
    }}
  }
  $a=Join-Path $r "logs\alerts-$today.jsonl"
  if(Test-Path $a){ Get-Content $a -Tail 20 -Encoding UTF8 | ForEach-Object {
    if($_ -match '付款|pay'){ Write-Output ("PAYALERT $k "+$_) } } }
}
$bd='C:\fudai-board\board-data.json'
if(Test-Path $bd){$i=Get-Item $bd; Write-Output ("BOARDFILE "+$i.LastWriteTime.ToString('yyyy-MM-ddTHH:mm:ss'))
  try{$bj=Get-Content $bd -Raw -Encoding UTF8 | ConvertFrom-Json
    foreach($k in @('huawei','xiaomi','iphone')){$sc=$bj.devices.$k.score
      if($sc){Write-Output ("BOARDSCORE $k joined="+$sc.joined+" confirmed="+$sc.confirmed+" pending="+$sc.pending+" lost="+$sc.lost+" won="+$sc.won)}}}
  catch{Write-Output "BOARDSCORE parse_fail"}}
else{Write-Output "BOARDFILE missing"}
foreach($t in @('FudaiRunner','FudaiWatchdog','FudaiXiaomiRunner','FudaiXiaomiWatchdog')){
  $task=Get-ScheduledTask -TaskName $t -ErrorAction SilentlyContinue
  if($task){ Write-Output ("TASK $t "+$task.State) } else { Write-Output "TASK $t missing" }
}
"""


def load_state():
    try:
        with open(STATE_FILE, encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return {"fps": {}, "ssh_fail": 0}


def save_state(st):
    if DRY:
        return
    os.makedirs(STATE_DIR, exist_ok=True)
    tmp = STATE_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(st, fh)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, STATE_FILE)


def fetch():
    enc = base64.b64encode(PS.encode("utf-16le")).decode()
    r = subprocess.run(SSH + ["powershell", "-NoProfile", "-EncodedCommand", enc],
                       capture_output=True, timeout=45)
    if r.returncode != 0:
        raise RuntimeError("ssh rc=%s %s" % (r.returncode, r.stderr.decode("utf-8", "replace")[:200]))
    return r.stdout.decode("utf-8", "replace")


def parse(text):
    d = {"events": [], "outages": {}, "files": {}, "status": {}, "stops": [], "tasks": {}, "payalerts": [], "boardfile": None, "boardscore": {}}
    for line in text.splitlines():
        line = line.strip().lstrip("\ufeff")
        if line.startswith("EVENT "):
            try:
                _, dev, raw = line.split(" ", 2)
                row = json.loads(raw)
                if not isinstance(row, dict): continue
                if "phase" in row:
                    d["outages"][dev] = row["phase"]
                # 兼容仅保存 phase 的旧快照。两种事件可在一次轮询内分别补齐。
                if "events" not in row and row.get("phase") in ("alerted","awaiting_business","recovered"):
                    kinds = ["adb_outage"]
                    if row["phase"] == "recovered": kinds.append("adb_outage_recovered")
                    row["events"] = [dict(row, kind=k) for k in kinds]
                for event in row.get("events", [row]):
                    if not isinstance(event, dict): continue
                    key, kind = event.get("incident_id"), event.get("kind")
                    if not key and event.get("escalate") is True and kind != "payment_page":
                        age = age_secs(event.get("ts"), datetime.datetime.now(TZ))
                        if age is None or not 0 <= age <= 900: continue
                        key = dev + "-" + str(event.get("src", "legacy")) + "-" + event["ts"]
                        event = dict(event, incident_id=key)
                    if isinstance(key, str) and key and isinstance(kind, str) and kind:
                        d["events"].append(dict(event, device=dev))
            except (TypeError, ValueError):
                continue
            continue
        if line.startswith("FILE "):
            p = line.split(" ")
            if len(p) >= 4:
                d["files"][(p[1], p[2])] = p[3]
        elif line.startswith("STATUS "):
            # STATUS huawei ts=... guard=null doing=...
            rest = line[7:]
            dev = rest.split(" ")[0]
            ts = guard = doing = ""
            for tok in rest.split(" "):
                if tok.startswith("ts="): ts = tok[3:]
                elif tok.startswith("guard="): guard = tok[6:]
                elif tok.startswith("doing="): doing = tok[6:]
            # doing may contain spaces: take everything after doing=
            if "doing=" in rest:
                doing = rest.split("doing=", 1)[1]
            d["status"][dev] = {"ts": ts, "guard": guard, "doing": doing}
        elif line.startswith("STOP "):
            p = line.split(" ")
            if len(p) >= 4:
                d["stops"].append((p[1], p[2], p[3]))
        elif line.startswith("TASK "):
            p = line.split(" ")
            if len(p) >= 3:
                d["tasks"][p[1]] = p[2]
        elif line.startswith("BOARDFILE "):
            d["boardfile"] = line[10:].strip()
        elif line.startswith("BOARDSCORE "):
            parts = line.split(" ")
            if len(parts) >= 3 and "=" in parts[2]:
                kv = {}
                for tok in parts[2:]:
                    if "=" in tok:
                        a,b = tok.split("=",1)
                        try: kv[a]=int(b)
                        except Exception: pass
                d["boardscore"][parts[1]] = kv
        elif line.startswith("PAYALERT "):
            d["payalerts"].append(line[9:])
    return d


def age_secs(ts_str, now):
    if not ts_str or ts_str == "missing":
        return None
    try:
        dt = datetime.datetime.fromisoformat(ts_str)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=TZ)
        return (now - dt).total_seconds()
    except Exception:
        return None


def period(now):
    m = now.hour * 60 + now.minute
    if 8 * 60 <= m < 15 * 60: return "golden_day"
    if 15 * 60 <= m < 20 * 60: return "gap"
    if m >= 20 * 60 or m < 90: return "golden_night"
    if m < 3 * 60: return "night_gap"      # 01:30-03:00用户定不抽待命到03:00整理
    return "organize"                       # 03:00-08:00


def anomalies(d, now):
    """返回 [(fingerprint, detail)]"""
    out = []
    per = period(now)
    m = now.hour * 60 + now.minute
    hw = d["status"].get("huawei", {})
    hw_doing = hw.get("doing", "")
    hw_standby = any(w in hw_doing for w in ("停抽", "待命", "整理", "runner结束", "程序结束"))
    hw_status_age = age_secs(hw.get("ts"), now)
    hw_actions_age = age_secs(d["files"].get(("huawei", "logs\\actions-%s.jsonl" % now.strftime("%Y%m%d"))), now)
    # actions file key uses today's date; fall back to any huawei actions key
    if hw_actions_age is None:
        for (dev, f), v in d["files"].items():
            if dev == "huawei" and "actions-" in f:
                hw_actions_age = age_secs(v, now)
    golden = per in ("golden_day", "golden_night")
    # 恢复窗口宽限：20:00-20:10 / 08:00-08:10 不判停更，之后仍待命=恢复失败
    resume_grace = (20 * 60 <= m < 20 * 60 + 10) or (8 * 60 <= m < 8 * 60 + 10)
    just_resumed = (20 * 60 + 10 <= m < 20 * 60 + 40) or (8 * 60 + 10 <= m < 8 * 60 + 40)

    if golden and not resume_grace:
        if hw_status_age is None or hw_status_age > 600:
            out.append(("huawei_status_stale", "华为状态记录停更 %s 秒 doing=%s" % (hw_status_age, hw_doing)))
        elif hw_actions_age is not None and hw_actions_age > 300 and hw.get("guard") == "null":
            out.append(("huawei_actions_stale", "华为黄金时段日志 %d 秒无新行且不在守房 doing=%s" % (hw_actions_age, hw_doing)))
        if just_resumed and hw_standby:
            out.append(("huawei_resume_failed", "恢复时刻后10分钟华为仍待命 doing=%s" % hw_doing))
    else:
        # 中间/整理/待确认待命：只查状态心跳与刷视频槽位
        if hw_status_age is not None and hw_status_age > 900:
            out.append(("huawei_standby_stale", "华为%s状态记录停更 %d 秒 doing=%s" % (per, hw_status_age, hw_doing)))
        if (per == "gap" and 15 * 60 + 45 <= m < 19 * 60 + 55) or (per == "night_gap" and 2 * 60 + 15 <= m < 2 * 60 + 55):
            gap_age = age_secs(d["files"].get(("huawei", "state\\gap_browse_state.json")), now)
            if gap_age is not None and gap_age > 2700:
                out.append(("huawei_gap_browse_stale", "中间时段刷视频记录 %d 秒未更新" % gap_age))

    # stop 残留超30分钟（维护暂停一般20分钟内）
    for dev, name, ts in d["stops"]:
        a = age_secs(ts, now)
        if a is not None and a > 1800:
            out.append(("%s_stop_stale" % dev, "%s %s 已存在 %d 秒" % (dev, name, a)))

    # 计划任务被禁用（维护暂停期间 watchdog 禁用且 stop 未超30分时不报）
    maint = any((age_secs(ts, now) or 99999) <= 1800 for _, _, ts in d["stops"])
    for t in ("FudaiRunner", "FudaiWatchdog", "FudaiXiaomiWatchdog"):
        if d["tasks"].get(t) == "Disabled" and not maint:
            out.append(("task_disabled_%s" % t, "计划任务 %s 被禁用" % t))

    # 小米：状态新鲜说明在跑，此时日志停更才异常；拔电归还状态旧属正常
    xm = d["status"].get("xiaomi", {})
    xm_status_age = age_secs(xm.get("ts"), now)
    xm_actions_age = None
    for (dev, f), v in d["files"].items():
        if dev == "xiaomi" and "actions-" in f:
            xm_actions_age = age_secs(v, now)
    if golden and xm_status_age is not None and xm_status_age <= 600 \
            and xm_actions_age is not None and xm_actions_age > 300 and xm.get("guard") == "null":
        out.append(("xiaomi_actions_stale", "小米在跑但日志 %d 秒无新行 doing=%s" % (xm_actions_age, xm.get("doing", ""))))

    # 新付款告警（15分钟内）
    for line in d["payalerts"]:
        try:
            j = json.loads(line.split(" ", 1)[1])
            a = age_secs(j.get("ts", ""), now)
            if a is not None and a <= 900:
                out.append(("pay_alert_%s" % j.get("ts", ""), "新付款告警 %s" % line[:200]))
        except Exception:
            pass
    return per, out

SNAPSHOT = os.path.expanduser("~/workspace/ts-spaces/iphone-fu-dai-kan-ban/board-snapshot.json")

def board_anomalies(d, now, st):
    """看板对账：云端快照 vs Windows board-data 同一份定性结果。
    不一致先自动重拉（重启采集器一次），连续2轮仍不一致才叫醒。
    非黄金时段看板不自动刷新（2026-12-19 用户定，手动点才刷新），
    快照停更与数字暂时对不上都属正常，不报警、不重启采集器。"""
    if period(now) not in ("golden_day", "golden_night"):
        st["board_mismatch"] = 0
        return []
    out = []
    try:
        snap = json.load(open(SNAPSHOT))
    except Exception as e:
        return [("board_snapshot_unreadable", "云端看板快照读不到 %s" % e)]
    snap_age = age_secs(snap.get("snapshot_at"), now)
    if snap_age is None or snap_age > 300:
        out.append(("board_snapshot_stale", "云端看板快照停更 %s 秒 snapshot_at=%s" % (snap_age, snap.get("snapshot_at"))))
    bf_age = age_secs(d.get("boardfile"), now)
    if bf_age is None or bf_age > 300:
        out.append(("board_windows_stale", "Windows看板数据停更 %s 秒" % bf_age))
    mismatch = []
    for k in ("huawei", "xiaomi", "iphone"):
        cloud = ((snap.get("devices") or {}).get(k) or {}).get("score") or {}
        win = d.get("boardscore", {}).get(k) or {}
        merged = ((snap.get("devices") or {}).get(k) or {}).get("merged_rounds") or []
        if cloud and merged and cloud.get("joined") != len(merged):
            mismatch.append("%s云端score.joined=%s但merged_rounds=%d" % (k, cloud.get("joined"), len(merged)))
        if cloud and win:
            for f in ("joined", "confirmed", "pending", "lost", "won"):
                if cloud.get(f) != win.get(f):
                    mismatch.append("%s.%s云端=%s Windows=%s" % (k, f, cloud.get(f), win.get(f)))
    if mismatch:
        st["board_mismatch"] = st.get("board_mismatch", 0) + 1
        if st["board_mismatch"] == 1 and not DRY:
            # 自动修复：重启云端采集器重拉一次
            try:
                subprocess.run(["pkill", "-f", "board_poller.py"], timeout=10)
                time.sleep(2)
                subprocess.Popen(["python3", os.path.expanduser("~/workspace/douyin-fudai/board_poller.py")],
                                 stdout=open(os.path.expanduser("~/workspace/douyin-fudai/board_poller.log"), "a"),
                                 stderr=subprocess.STDOUT, start_new_session=True)
            except Exception:
                pass
        if st["board_mismatch"] >= 2:
            out.append(("board_score_mismatch", "看板数字不一致(自动重拉后仍不一致)：%s" % "；".join(mismatch)))
    else:
        st["board_mismatch"] = 0
    return out


def main():
    now = datetime.datetime.now(TZ)
    st = load_state()
    # 测试开关：模拟异常叫醒一次
    if os.path.exists(FORCE_FILE) and not DRY:
        try:
            os.remove(FORCE_FILE)
        except Exception:
            pass
        print("WAKE\t探活测试模拟异常\t" + json.dumps(
            {"test": True, "at": now.isoformat(timespec="seconds"),
             "detail": "用户担心异常没反应，这是模拟异常实测叫醒，不是真故障"},
            ensure_ascii=False))
        return
    try:
        text = fetch()
    except Exception as e:
        st["ssh_fail"] = st.get("ssh_fail", 0) + 1
        if st["ssh_fail"] >= 2:
            fps = {"channel_down": "SSH 连 Windows 连续 %d 次失败：%s" % (st["ssh_fail"], e)}
            decide(st, fps, now, "channel")
        else:
            save_state(st)
            print("SILENT\tSSH 失败第1次，下轮再判\t{}")
        return
    st["ssh_fail"] = 0
    d = parse(text)
    per, anoms = anomalies(d, now)
    anoms = anoms + board_anomalies(d, now, st)
    fps = {fp: detail for fp, detail in anoms}
    for dev, phase in d["outages"].items():
        if phase in ("alerted", "awaiting_business"):
            for suffix in ("status_stale", "actions_stale", "resume_failed", "standby_stale"):
                fps.pop(dev + "_" + suffix, None)
    decide(st, fps, now, per, d["events"])


def decide(st, fps, now, per, events=()):
    epoch = now.timestamp()
    old = st.get("fps", {})
    wake_list, new_fps = [], {}
    for fp, detail in fps.items():
        rec = old.get(fp)
        if rec is None:
            wake_list.append((fp, detail, "new"))
            new_fps[fp] = {"first": epoch, "last_wake": epoch}
        elif epoch - rec.get("last_wake", 0) > 1800:
            wake_list.append((fp, detail, "escalate_30m"))
            new_fps[fp] = {"first": rec.get("first", epoch), "last_wake": epoch}
        else:
            new_fps[fp] = rec
    st["fps"] = new_fps  # 消失的指纹自动清除=恢复
    emitted = st.setdefault("incident_wakes", {})
    fresh = []
    for event in sorted(events, key=lambda e: e["kind"] == "adb_outage_recovered"):
        key = json.dumps([event["incident_id"], event["kind"]], separators=(",", ":"))
        if key not in emitted:
            emitted[key] = epoch
            fresh.append(event)
    if wake_list or fresh:
        payload = {"period": per, "at": now.isoformat(timespec="seconds"), "events": fresh,
                   "anomalies": [{"fp": f, "detail": d, "kind": k} for f, d, k in wake_list]}
        details = []
        for e in fresh:
            msg = e.get("operator_action") or ("业务已恢复" if e["kind"] == "adb_outage_recovered" else "需核查")
            details.append(f"{e['device']} {e['kind']} {msg}")
        reason = "福袋探活：" + "；".join(details + [d for _, d, _ in wake_list])[:300]
        print("WAKE\t%s\t%s" % (" ".join(reason.split()), json.dumps(payload, ensure_ascii=False)), flush=True)
    else:
        print("SILENT\t无新增告警 period=%s active_fps=%s\t{}" % (per, list(fps.keys())))
    # 仅记已输出。输出后崩溃可重放，Muse 须按同键幂等转发并另存回执。
    save_state(st)


if __name__ == "__main__":
    if DRY or os.name != "posix":
        main()
    else:
        import fcntl
        os.makedirs(STATE_DIR, exist_ok=True)
        with open(STATE_FILE + ".lock", "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            main()
