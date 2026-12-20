#!/usr/bin/env python3
"""只读轮询 Windows 福袋记录（华为 C:\\fudai + 小米 C:\\fudai-xiaomi），写看板快照 JSON。

看板1217 口径：
- 不操作手机、不改抽奖程序、不写 Windows 正式数据。
- fetched_at 只表示最后一次成功读到源记录的时刻；失败时不刷新它，
  只更新 snapshot_at / last_attempt_at / consecutive_failures，避免旧数据冒充实时。
- 每台分开记录 source_ts（status.ts）、fetched_at（本次读到时刻）、
  actions_fetched_at（今日记录读到时刻）。页面判断停更必须用 source_ts 现算年龄。
- 停更只说明记录没更新；只有 status.doing 明写 runner/程序结束时才记
  runner_ended 证据，绝不凭停更断定停抽或拔电。
- 先读双台 status，再读双台今日记录；今日记录超时只降级今日记录，
  不丢弃已经读到的 status。错误只记类别，不把 SSH 命令/内部细节写进快照或日志。
- 小米运行状态（2026-12-18 用户要求看板标明暂停充电）：只读小米
  state/display_profile.json——四条件（家里WiFi+充电+没人用+adb连通）
  满足开抽时 desired_profile=draw，拔电/有人用/停抽归还时恢复
  original，reason 写明原因、updated_at 是转换时刻。只带
  profile/desired/pending/reason/updated_at，reason 里的 WiFi 名与
  前台包名去掉；读不到就 run_state=null，页面写状态未知，不编。
- 参加后截图（2026-12-18 用户要求贴到看板对应位置）：只读 actions 里的
  「参加成功截图」记录，按同台、同房间名、截图时间在开奖前 300 秒到开奖后
  30 秒内匹配到今日轮次和当前守房；匹配不上就不贴，绝不拿别的轮次的图冒充。
  截图在 runner 进房守房时拍，未确认轮次也会拍，所以快照只给截图 id 和时间，
  不凭截图改参加/确认口径。压缩图由独立线程增量读取一次并缓存到本地
  board-shots 目录（Windows 上先压成 320 宽缩略图 + 720 宽大图再传，
  不传 1MB 多的原图），状态轮询不等截图，截图读失败不影响状态更新。
"""
import base64
import datetime
import fcntl
import hashlib
import json
import os
import queue
import re
import select
import shutil
import subprocess
import threading
import time

OUT = "/home/hatch/workspace/goals/douyin-lucky-bag-drawing/hidden_files/board-snapshot.json"
OUT2 = "/home/hatch/workspace/ts-spaces/iphone-fu-dai-kan-ban/board-snapshot.json"
CLOUD = "/home/hatch/workspace/douyin-fudai/cloud-status.json"
LOCK = "/home/hatch/workspace/douyin-fudai/board_poller.lock"
# 手动刷新触发文件：看板「重新获取」写入当前时间戳，非黄金时段采集
# 只在触发文件比上次采集新时拉一次（2026-12-19 用户定：黄金时段结束
# 后不用 2 分钟刷新，手动点才刷新）。
TRIGGERS = ("/home/hatch/workspace/douyin-fudai/board-refresh-trigger",
            # 看板服务端文件系统视图只到空间目录，手动刷新触发写这份
            "/home/hatch/workspace/ts-spaces/iphone-fu-dai-kan-ban/board-refresh-trigger",
            # 看板服务端 privileged 写文件落不了宿主机，但手动刷新写
            # app.db 落宿主机（wal mtime 前进）；定时 refreshBoard 非
            # 黄金时段不写 DB，故 wal 前进即手动刷新信号。
            "/home/hatch/workspace/ts-spaces/iphone-fu-dai-kan-ban/app.db-wal")
SSH = ["ssh", "-i", "/home/hatch/.ssh/id_ed25519", "-p", "15564",
       "-o", "ConnectTimeout=8", "-o", "BatchMode=yes",
       "-o", "ServerAliveInterval=5", "-o", "ServerAliveCountMax=2",
       "18501@127.0.0.1"]
TZ = datetime.timezone(datetime.timedelta(hours=8))
DEVICES = [("huawei", "华为", r"C:\fudai"), ("xiaomi", "小米", r"C:\fudai-xiaomi"),
           ("iphone", "iPhone", r"C:\fudai-iphone")]
DEVICE_ROOTS = {key: root for key, _label, root in DEVICES}
STALE_SECS = 180
FETCH_DEADLINE_SECS = 30
SHOT_DIR = "/home/hatch/workspace/goals/douyin-lucky-bag-drawing/hidden_files/board-shots"
# 看板服务端读不到 goals 目录，截图须像快照一样镜像一份到空间目录，
# 页面 getShot 实际读的是这份镜像；镜像没到之前 available=false，页面显示读取中。
SHOT_MIRROR_DIR = "/home/hatch/workspace/ts-spaces/iphone-fu-dai-kan-ban/board-shots"
# 截图在进房守房时拍，正常在开奖前；窗口外不匹配，防贴错轮次。
SHOT_BEFORE_DRAW_SECS = 300
SHOT_AFTER_DRAW_SECS = 30
SHOT_ID_RE = re.compile(r"^(huawei|xiaomi|iphone)-\d{8}-\d{6}-[0-9a-f]{8}$")
# 核验确认的唯一原始证据：action=确认 且 result 以「参加成功 …真实开奖<iso>，」开头
# （与 Windows board_preprocess 同口径）。轮次汇总不带 confirmed 字段，
# 不能凭汇总当确认，也不能因没字段把已确认轮全记不明。
SUCCESS_RE = re.compile(r"^参加成功 .*真实开奖(\S+?)，")


def now_dt():
    return datetime.datetime.now(TZ)


def is_golden(dt):
    """黄金时段 08:00–15:00、20:00–次日01:30 自动刷新；其余时段
    （15:00–20:00、01:30–08:00）自动刷新跳过，手动点才拉一次。"""
    mins = dt.hour * 60 + dt.minute
    return (8 * 60 <= mins < 15 * 60) or mins >= 20 * 60 or mins < 90


def trigger_mtime():
    best = 0.0
    for path in TRIGGERS:
        try:
            best = max(best, os.path.getmtime(path))
        except OSError:
            pass
    return best


def iso(dt):
    return dt.isoformat(timespec="seconds") if dt else None


def parse_iso(value):
    try:
        dt = datetime.datetime.fromisoformat(str(value))
        return dt if dt.tzinfo else dt.replace(tzinfo=TZ)
    except Exception:
        return None


def error_category(text, returncode=None, timed_out=False):
    """把原始错误压成大白话类别；原文不进快照/日志。"""
    if timed_out:
        return "timeout", "读 Windows 记录超时"
    low = (text or "").lower()
    if "connection reset" in low:
        return "connection_reset", "到 Windows 的连接被重置"
    if "connection refused" in low:
        return "connection_refused", "到 Windows 的连接被拒绝"
    if "permission denied" in low or "authentication" in low:
        return "auth", "读 Windows 记录的登录被拒绝"
    if "timed out" in low or "timeout" in low:
        return "timeout", "读 Windows 记录超时"
    if returncode:
        return "ssh_exit_%s" % returncode, "读 Windows 记录失败"
    return "unknown", "读 Windows 记录失败"


def runner_ended_evidence(status):
    doing = str((status or {}).get("doing") or "")
    if "runner结束" in doing or "抽奖程序已结束" in doing or "程序结束" in doing:
        return True, "状态记录写明抽奖程序已结束"
    return None, None


def device_error(label, status, age):
    ended, evidence = runner_ended_evidence(status)
    if age is None:
        return "没有读到%s的记录时间，当前状态未知" % label, ended, evidence
    if age < -STALE_SECS:
        return "%s记录时间比现在晚 %d 秒，时钟可能不一致" % (label, -age), ended, evidence
    if age > STALE_SECS:
        if ended:
            return ("%s记录停在 %d 秒前，状态写明抽奖程序已结束；"
                    "是否拔电没有证据" % (label, age)), ended, evidence
        return ("%s记录已停更 %d 秒，原因未知；"
                "不能据此断定停抽或拔电" % (label, age)), ended, evidence
    return None, ended, evidence


def build_powershell(today):
    """每项独立帧：FRAME <device> <status|actions> <ok|missing|error> [base64]。

    空 actions 也发 ok 帧（载荷可为空），绝不靠位置/空行对齐，防串台。
    Select-String 模式容忍 JSON 冒号两侧空格变化。
    """
    parts = []
    for key, _label, root in DEVICES:
        parts.append(
            "try{if(Test-Path '%s\\state\\status-now.json')"
            "{[Console]::Out.WriteLine('FRAME %s status ok '+"
            "[Convert]::ToBase64String([IO.File]::ReadAllBytes("
            "'%s\\state\\status-now.json')))}"
            "else{[Console]::Out.WriteLine('FRAME %s status missing')}}"
            "catch{[Console]::Out.WriteLine('FRAME %s status error')};"
            "[Console]::Out.Flush();" % (root, key, root, key, key)
        )
    parts.append(
        "try{if(Test-Path 'C:\\fudai-xiaomi\\state\\display_profile.json')"
        "{[Console]::Out.WriteLine('FRAME xiaomi profile ok '+"
        "[Convert]::ToBase64String([IO.File]::ReadAllBytes("
        "'C:\\fudai-xiaomi\\state\\display_profile.json')))}"
        "else{[Console]::Out.WriteLine('FRAME xiaomi profile missing')}}"
        "catch{[Console]::Out.WriteLine('FRAME xiaomi profile error')};"
        "[Console]::Out.Flush();"
    )
    for key, _label, root in DEVICES:
        parts.append(
            "$p='%s\\logs\\actions-%s.jsonl';"
            "try{if(Test-Path $p){$sel=@(Select-String -Path $p "
            "-Pattern '\"action\"\\s*:\\s*\"(错过|轮次汇总|参加成功截图|守房截图未确认|守房/开奖|确认)\"' -Encoding UTF8 "
            "| ForEach-Object {$_.Line});"
            "[Console]::Out.WriteLine('FRAME %s actions ok '+"
            "[Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes("
            "($sel -join \"`n\"))))}"
            "else{[Console]::Out.WriteLine('FRAME %s actions missing')}}"
            "catch{[Console]::Out.WriteLine('FRAME %s actions error')};" %
            (root, today, key, key, key)
        )
    # 查通知定性覆盖与 Windows 预处理同口径：直读回退也必须套，
    # 否则 exclude/lost 不生效，云端数字与 Windows 对不上（2026-12-19）。
    parts.append(
        "try{if(Test-Path 'C:\\\\fudai-board\\\\result_overrides.json')"
        "{[Console]::Out.WriteLine('FRAME board overrides ok '+"
        "[Convert]::ToBase64String([IO.File]::ReadAllBytes("
        "'C:\\\\fudai-board\\\\result_overrides.json')))}"
        "else{[Console]::Out.WriteLine('FRAME board overrides missing')}}"
        "catch{[Console]::Out.WriteLine('FRAME board overrides error')};"
        "[Console]::Out.Flush();"
    )
    return "".join(parts)


def parse_frames(lines):
    """把帧行解析成 {(device,kind): (state,payload)}；非帧行忽略。"""
    frames = {}
    for line in lines:
        parts = line.split(" ", 4)
        if len(parts) < 4 or parts[0] != "FRAME":
            continue
        _tag, device, kind, state = parts[:4]
        if (device, kind) != ("board", "overrides") and (
                device not in ("huawei", "xiaomi", "iphone")
                or kind not in ("status", "actions", "profile")):
            continue
        if state not in ("ok", "missing", "error"):
            continue
        payload = parts[4].strip() if len(parts) > 4 else ""
        frames[(device, kind)] = (state, payload)
    return frames


def run_fetch(today, deadline_secs=FETCH_DEADLINE_SECS):
    """流式读帧；拿到任一 status 帧后 actions 超时可部分成功，逐项隔离。"""
    ps = build_powershell(today)
    enc = base64.b64encode(ps.encode("utf-16le")).decode()
    started = time.monotonic()
    proc = subprocess.Popen(
        SSH + ["powershell", "-NoProfile", "-EncodedCommand", enc],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    lines, buf, payload = [], b"", 0
    timed_out = False
    try:
        fd = proc.stdout.fileno()
        while len(parse_frames(lines)) < 8:
            remaining = deadline_secs - (time.monotonic() - started)
            if remaining <= 0:
                timed_out = True
                break
            ready, _, _ = select.select([fd], [], [], min(remaining, 1.0))
            if not ready:
                if proc.poll() is not None:
                    break
                continue
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            payload += len(chunk)
            buf += chunk
            while b"\n" in buf:
                raw, buf = buf.split(b"\n", 1)
                line = raw.strip().decode("ascii", "ignore")
                if line:
                    lines.append(line)
        # buf 里残留的无换行内容是截断帧，丢弃不解析，防半帧串台。
        truncated = bool(buf.strip())
        if timed_out or len(parse_frames(lines)) < 8:
            if proc.poll() is None:
                proc.kill()
        try:
            _out, err = proc.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            _out, err = proc.communicate(timeout=5)
            timed_out = True
    finally:
        if proc.poll() is None:
            proc.kill()
    duration_ms = int((time.monotonic() - started) * 1000)
    stderr = (err or b"").decode("utf-8", "ignore")
    frames = parse_frames(lines)
    status_frames = [k for k in frames if k[1] == "status"]
    if not status_frames:
        cat, msg = error_category(stderr, proc.returncode, timed_out)
        raise FetchError(cat, msg, duration_ms, payload)
    return {
        "frames": frames,
        "partial_actions": len(frames) < 8,
        "truncated": truncated,
        "timed_out": timed_out,
        "duration_ms": duration_ms,
        "payload_bytes": payload,
        "returncode": proc.returncode,
    }


class FetchError(Exception):
    def __init__(self, category, message, duration_ms=0, payload_bytes=0):
        super().__init__(message)
        self.category = category
        self.message = message
        self.duration_ms = duration_ms
        self.payload_bytes = payload_bytes


def shot_file_paths(shot_id):
    return (os.path.join(SHOT_DIR, shot_id + "-thumb.jpg"),
            os.path.join(SHOT_DIR, shot_id + "-large.jpg"))


def shot_cached(shot_id):
    if not shot_id or not SHOT_ID_RE.match(str(shot_id)):
        return False
    thumb, large = shot_file_paths(str(shot_id))
    return os.path.isfile(thumb) and os.path.isfile(large)


def mirror_shot_files(shot_id):
    """把已缓存的缩略图+大图镜像到空间目录；已一致则不动。"""
    if not shot_cached(shot_id):
        return False
    try:
        os.makedirs(SHOT_MIRROR_DIR, exist_ok=True)
        for src in shot_file_paths(str(shot_id)):
            dst = os.path.join(SHOT_MIRROR_DIR, os.path.basename(src))
            if os.path.isfile(dst) and os.path.getsize(dst) == os.path.getsize(src):
                continue
            tmp = dst + ".tmp"
            shutil.copyfile(src, tmp)
            os.replace(tmp, dst)
        return True
    except Exception:
        return False


def shot_available(shot_id):
    # 页面只能读空间镜像，镜像齐了才算可显示。
    if not shot_cached(shot_id):
        return False
    return all(os.path.isfile(os.path.join(SHOT_MIRROR_DIR, os.path.basename(p)))
               for p in shot_file_paths(str(shot_id)))


def public_shot(shot):
    """快照里只放 id/时间/是否已读到，不放 Windows 路径。"""
    if not shot:
        return None
    return {"id": shot["id"], "ts": shot["ts"],
            "available": shot_available(shot["id"])}


def parse_shot_record(o, device_key):
    """只认本台 shots 目录下的有效 PNG 记录；路径异常一律不贴。"""
    root = DEVICE_ROOTS.get(device_key)
    ts_dt = parse_iso(o.get("ts_start"))
    if not root or not ts_dt or not o.get("room"):
        return None
    m = re.match(r"^(C:\\.+?\.png)\s+\d+字节 有效PNG$", str(o.get("result") or ""))
    if not m:
        return None
    path = m.group(1)
    prefix = root + r"\shots" + "\\"
    if not path.lower().startswith(prefix.lower()):
        return None
    # 文件名里房间名常带 "..."，不能把省略号当路径穿越；只许 shots 下一层文件。
    rest = path[len(prefix):]
    if not rest or "\\" in rest or "/" in rest or rest in (".", ".."):
        return None
    digest = hashlib.sha1(path.encode("utf-8")).hexdigest()[:8]
    shot_id = "%s-%s-%s" % (device_key, ts_dt.strftime("%Y%m%d-%H%M%S"), digest)
    return {"id": shot_id, "room": o.get("room"), "ts": o.get("ts_start"),
            "ts_dt": ts_dt, "path": path}


def match_shot(shots, room, draw_dt, used_ids=None):
    """同房间、截图在开奖前 300 秒到开奖后 30 秒内，取离得最近的一张。"""
    if not room or not draw_dt:
        return None
    best = None
    for shot in shots or []:
        if shot.get("room") != room:
            continue
        if used_ids is not None and shot["id"] in used_ids:
            continue
        delta = (draw_dt - shot["ts_dt"]).total_seconds()
        if -SHOT_AFTER_DRAW_SECS <= delta <= SHOT_BEFORE_DRAW_SECS:
            if best is None or shot["ts_dt"] > best["ts_dt"]:
                best = shot
    return best


def attach_shots_to_rounds(rounds, shots, used=None):
    """每张截图只贴一轮；匹配不上 shot=None 不冒充；核验未确认不贴成功图。"""
    used = used if used is not None else set()
    matched = []
    for rnd in rounds:
        shot = None if rnd.get("confirmed") is False else match_shot(
            shots, rnd.get("room"), parse_iso(rnd.get("draw_at")), used)
        if shot:
            used.add(shot["id"])
            matched.append(shot)
        rnd["shot"] = public_shot(shot)
        rnd.setdefault("unconfirmed_shot", None)
    return matched


def attach_unconfirmed_shots(rounds, ushshots, used=None):
    """未确认守房截图单独字段，明确非成功证据（2026-12-19 用户问无截图）。"""
    used = used if used is not None else set()
    matched = []
    for rnd in rounds:
        if rnd.get("confirmed") is not False:
            rnd["unconfirmed_shot"] = None
            continue
        # 未确认截图常在核验重试跨过开奖后才拍完（实测晚31-57秒），
        # 窗口放宽到开奖后120秒并取离得最近的一张防贴到下一轮。
        draw_dt = parse_iso(rnd.get("draw_at"))
        shot = None
        if draw_dt:
            cands = [s for s in ushshots
                     if s.get("room") == rnd.get("room")
                     and s["id"] not in used
                     and -120 <= (draw_dt - s["ts_dt"]).total_seconds() <= 300]
            if cands:
                shot = min(cands, key=lambda s: abs(
                    (draw_dt - s["ts_dt"]).total_seconds()))
        if shot:
            used.add(shot["id"])
            matched.append(shot)
        rnd["unconfirmed_shot"] = public_shot(shot)
    return matched


def refresh_snapshot_shots(snap):
    """截图后台读到后，下一次写快照时把 available 更新为真。"""
    for dev in ((snap or {}).get("devices") or {}).values():
        for rounds in (dev.get("today_rounds") or [],
                       dev.get("merged_rounds") or []):
            for rnd in rounds:
                for field in ("shot", "unconfirmed_shot"):
                    shot = rnd.get(field)
                    if shot:
                        shot["available"] = shot_available(shot.get("id"))
        guard_shot = dev.get("guard_shot")
        if guard_shot:
            guard_shot["available"] = shot_available(guard_shot.get("id"))


_shot_queue = queue.Queue()
_shot_queued = set()
_shot_attempts = {}
_shot_lock = threading.Lock()


def enqueue_shots(shots):
    for shot in shots or []:
        shot_id = shot["id"]
        if shot_cached(shot_id):
            mirror_shot_files(shot_id)
            continue
        with _shot_lock:
            if shot_id in _shot_queued or _shot_attempts.get(shot_id, 0) >= 5:
                continue
            _shot_queued.add(shot_id)
        _shot_queue.put(shot)


def _fetch_shots_batch(batch):
    """在 Windows 上把原图压成缩略图+大图再传，不传 1MB 多的原图，不写 Windows。"""
    payload = base64.b64encode(json.dumps(
        [{"id": s["id"], "path": s["path"]} for s in batch],
        ensure_ascii=False).encode("utf-8")).decode()
    script = (
        "import io,base64,json\n"
        "from PIL import Image\n"
        "items=json.loads(base64.b64decode(%r))\n"
        "for it in items:\n"
        "    try:\n"
        "        im=Image.open(it['path']).convert('RGB')\n"
        "        outs=[]\n"
        "        for w,q in ((320,65),(720,75)):\n"
        "            ww=min(w,im.width); hh=int(im.height*ww/im.width)\n"
        "            buf=io.BytesIO(); im.resize((ww,hh)).save(buf,'JPEG',quality=q,optimize=True)\n"
        "            outs.append(base64.b64encode(buf.getvalue()).decode())\n"
        "        print('SHOT',it['id'],outs[0],outs[1],flush=True)\n"
        "    except Exception:\n"
        "        print('ERR',it['id'],flush=True)\n" % payload)
    code_b64 = base64.b64encode(script.encode("utf-8")).decode()
    remote = "python -c \"import base64;exec(base64.b64decode('%s'))\"" % code_b64
    proc = subprocess.run(SSH + [remote], stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, timeout=40)
    wanted = {s["id"] for s in batch}
    done = set()
    os.makedirs(SHOT_DIR, exist_ok=True)
    for line in proc.stdout.decode("ascii", "ignore").splitlines():
        parts = line.split(" ")
        if len(parts) != 4 or parts[0] != "SHOT" or parts[1] not in wanted:
            continue
        shot_id = parts[1]
        if not SHOT_ID_RE.match(shot_id):
            continue
        try:
            thumb = base64.b64decode(parts[2], validate=True)
            large = base64.b64decode(parts[3], validate=True)
        except Exception:
            continue
        if not (5000 < len(thumb) < 400000 and 5000 < len(large) < 600000):
            continue
        if thumb[:2] != b"\xff\xd8" or large[:2] != b"\xff\xd8":
            continue
        thumb_path, large_path = shot_file_paths(shot_id)
        for path, body in ((thumb_path, thumb), (large_path, large)):
            tmp = path + ".tmp"
            with open(tmp, "wb") as f:
                f.write(body)
            os.replace(tmp, path)
        mirror_shot_files(shot_id)
        done.add(shot_id)
    return done


def _shot_worker():
    while True:
        batch = [_shot_queue.get()]
        while len(batch) < 4:
            try:
                batch.append(_shot_queue.get_nowait())
            except queue.Empty:
                break
        try:
            done = _fetch_shots_batch(batch)
        except Exception:
            done = set()
        for shot in batch:
            shot_id = shot["id"]
            with _shot_lock:
                _shot_queued.discard(shot_id)
                if shot_id not in done:
                    _shot_attempts[shot_id] = _shot_attempts.get(shot_id, 0) + 1
                    attempts = _shot_attempts[shot_id]
                else:
                    attempts = 0
            if shot_id in done:
                print(iso(now_dt()), "shot cached", shot_id, flush=True)
            elif attempts < 5:
                # 读不到就晚点再试，不堵状态轮询，也不反复猛读。
                timer = threading.Timer(90, enqueue_shots, args=([shot],))
                timer.daemon = True
                timer.start()
            else:
                print(iso(now_dt()), "shot fetch gave up", shot_id, flush=True)


def start_shot_worker():
    try:
        os.makedirs(SHOT_DIR, exist_ok=True)
        os.makedirs(SHOT_MIRROR_DIR, exist_ok=True)
        cutoff = time.time() - 3 * 86400
        for directory in (SHOT_DIR, SHOT_MIRROR_DIR):
            for name in os.listdir(directory):
                path = os.path.join(directory, name)
                if name.endswith(".jpg") and os.path.isfile(path) \
                        and os.path.getmtime(path) < cutoff:
                    os.remove(path)
        # 启动时把已有缓存补齐镜像，重启/旧图不显示读取中。
        for name in os.listdir(SHOT_DIR):
            m = re.match(r"^((?:huawei|xiaomi|iphone)-\d{8}-\d{6}-[0-9a-f]{8})-(?:thumb|large)\.jpg$", name)
            if m:
                mirror_shot_files(m.group(1))
    except Exception:
        pass
    thread = threading.Thread(target=_shot_worker, daemon=True,
                              name="board-shot-fetcher")
    thread.start()
    return thread


def parse_actions(frame, device_key):
    """frame=(state,payload)。ok 空载荷是真空（0 条），missing/error 返回 None。

    返回 (rounds, missed, shots)；shots 是内部记录（含 Windows 路径），
    只用于匹配和后台读取，绝不原样进快照。
    """
    if not frame or frame[0] != "ok":
        return None
    if not frame[1]:
        return [], 0, [], [], []
    raw = base64.b64decode(frame[1]).decode("utf-8", "ignore")
    rounds, missed, shots, ushshots, guard_rounds = [], 0, [], [], []
    seen, seen_missed, seen_shots, seen_us, seen_g, confirmed_keys = set(), set(), set(), set(), set(), set()
    for line in raw.splitlines():
        try:
            o = json.loads(line)
        except Exception:
            continue
        if o.get("action") == "错过":
            k = (o.get("room"), o.get("prize"), o.get("draw_at") or o.get("ts_start"),
                 o.get("result"))
            if k in seen_missed:
                continue
            seen_missed.add(k)
            missed += 1
        elif o.get("action") == "轮次汇总" and o.get("draw_at"):
            k = (o.get("room"), o.get("prize"), o.get("draw_at"))
            if k in seen:
                continue
            seen.add(k)
            result = str(o.get("result", ""))
            if "结果:" in result:
                result = result.split("结果:", 1)[1].strip()
            rounds.append({"room": o.get("room"), "prize": o.get("prize"),
                           "draw_at": o.get("draw_at"), "result": result})
        elif o.get("action") == "参加成功截图":
            shot = parse_shot_record(o, device_key)
            if shot and shot["id"] not in seen_shots:
                seen_shots.add(shot["id"])
                shots.append(shot)
        elif o.get("action") == "守房截图未确认":
            shot = parse_shot_record(o, device_key)
            if shot and shot["id"] not in seen_us:
                seen_us.add(shot["id"])
                ushshots.append(shot)
        elif o.get("action") == "守房/开奖" and o.get("draw_at") and o.get("room"):
            k = (o.get("room"), o.get("draw_at"))
            if k not in seen_g:
                seen_g.add(k)
                guard_rounds.append({"room": o.get("room"),
                                     "prize": o.get("prize") or "",
                                     "draw_at": o.get("draw_at"),
                                     "result": str(o.get("result") or ""),
                                     "confirmed": False})
        elif o.get("action") == "确认":
            m = SUCCESS_RE.match(str(o.get("result") or ""))
            if m and o.get("room"):
                confirmed_keys.add((o["room"], m.group(1)))
    # 汇总轮次按同房间+真实开奖时间对确认行：对上=True，对不上=False
    # （状态不明，不贴成功图）。与 Windows 预处理同口径。
    for rnd in rounds:
        rnd["confirmed"] = (rnd.get("room"), rnd.get("draw_at")) in confirmed_keys
    rounds.sort(key=lambda x: x["draw_at"])
    shots.sort(key=lambda x: x["ts_dt"])
    ushshots.sort(key=lambda x: x["ts_dt"])
    guard_rounds.sort(key=lambda x: x["draw_at"])
    return rounds, missed, shots, ushshots, guard_rounds


def parse_run_state(frame):
    """小米 display_profile -> 看板 run_state；读不到/读不懂返回 None。

    reason 只留大白话原因：括号里的 WiFi 名/前台包名去掉，不带内部细节。
    """
    if not frame or frame[0] != "ok" or not frame[1]:
        return None
    try:
        data = json.loads(base64.b64decode(frame[1]).decode("utf-8", "replace"))
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    reason = str(data.get("reason") or "")
    reason = re.sub(r"\([^)]*\)", "", reason).strip(" :：")
    return {
        "profile": data.get("profile") if data.get("profile") in ("draw", "original") else None,
        "desired_profile": data.get("desired_profile")
        if data.get("desired_profile") in ("draw", "original") else None,
        "pending": bool(data.get("pending")),
        "reason": reason[:80] or None,
        "updated_at": data.get("updated_at") if parse_iso(data.get("updated_at")) else None,
    }


# ---- 与 Windows board_preprocess 同口径的名称清洗与合并战绩 ----
# 预处理读不到时云端直读回退也必须给出同样的 merged_rounds/score，
# 不能回退就没战绩或口径不同（2026-12-18 confirmed 全记不明事故后补）。
KNOWN_HOSTS = ["陈泽", "陈伯", "旭旭宝宝", "彩虹夫妇", "琦儿", "陈三废姐弟",
               "高芋芋", "秦磊", "国岳", "潮爸老刘", "刘媛媛", "贾乃亮",
               "孙坚", "巴图", "四火姐姐", "孙铱", "董先生", "小小101"]
PRIZE_RE = re.compile(r"(iPhone\s?\d+\s?(?:Pro\s?Max|Pro|Plus)?|苹果\s?\d+\s?(?:Pro\s?Max|Pro)?|"
                      r"iPad|MacBook|红米[^\s，。]*|小米[^\s，。]*|华为[^\s，。]*)", re.I)


def clean_room_display(room):
    raw = str(room or "").strip()
    for h in KNOWN_HOSTS:
        if h in raw:
            rest = raw.split(h, 1)[1].lstrip()
            if rest.startswith("·"):
                suffix = rest[1:].strip(" .。·）)（(")
                suffix = re.sub(r"[.。…]+$", "", suffix)[:8]
                if len(suffix) > 1 and not suffix.startswith(("专属", "直播")):
                    return h + "·" + suffix
                return h
            tail = rest.strip(" .。·）)（(")
            tail = re.sub(r"\.+$", "", tail)[:8]
            return h + tail if tail and not tail.startswith(("专属", "直播")) else h
    s = re.sub(r"^[）)（(\s·.]+", "", raw)
    s = re.sub(r"[.。…]+$", "", s).strip()
    return s[:16] or "房间没读清"


def clean_prize_display(prize):
    raw = str(prize or "").strip()
    m = PRIZE_RE.search(raw.replace(" ", ""))
    if m:
        return m.group(1)
    if "会员红包" in raw:
        return "会员红包"
    return "奖品没读清"


def _is_won(res):
    """真中奖判定: 含中奖且不含未中/没中/需核实。
    「弹窗含中奖字样需核实」是优惠券弹窗待查, 不是中奖 (2026-12-20 won2假中奖)。"""
    res = str(res or "")
    return "中奖" in res and "未中" not in res and "没中" not in res and "需核实" not in res


def merge_and_score(today_rounds, stats_rounds, guard_rounds=None):
    """合并去重（同房间+开奖时间），战绩聚合。与 board_preprocess 同口径。"""
    merged, seen = [], {}
    for src in (stats_rounds, today_rounds, guard_rounds):
        for r in src or []:
            if not isinstance(r, dict) or not r.get("draw_at"):
                continue
            k = (r.get("room"), r.get("draw_at"))
            if k in seen:
                old = seen[k]
                if not old.get("shot") and r.get("shot"):
                    old["shot"] = r["shot"]
                if not old.get("unconfirmed_shot") and r.get("unconfirmed_shot"):
                    old["unconfirmed_shot"] = r["unconfirmed_shot"]
                if r.get("confirmed") is True:
                    old["confirmed"] = True
                elif old.get("confirmed") is None and r.get("confirmed") is not None:
                    old["confirmed"] = r["confirmed"]
                old_res, new_res = str(old.get("result") or ""), str(r.get("result") or "")
                if ("未中" in new_res or "没中" in new_res
                        or _is_won(new_res)) \
                        and "未中" not in old_res and "没中" not in old_res:
                    old["result"] = r["result"]
                continue
            item = dict(r)
            seen[k] = item
            merged.append(item)
    for r in merged:
        if r.get("confirmed") is False:
            r["shot"] = None
        elif r.get("confirmed") is True:
            r["unconfirmed_shot"] = None
    merged.sort(key=lambda x: x.get("draw_at") or "")
    for r in merged:
        r["room_display"] = clean_room_display(r.get("room"))
        r["prize_display"] = clean_prize_display(r.get("prize"))
    score = {"joined": len(merged), "confirmed": 0, "unknown": 0,
             "won": 0, "lost": 0, "pending": 0, "by_prize": {}}
    for r in merged:
        res = str(r.get("result") or "")
        conf = r.get("confirmed")
        if conf is True:
            score["confirmed"] += 1
        elif conf is False or conf is None:
            score["unknown"] += 1
        if _is_won(res):
            score["won"] += 1
        elif "未中" in res or "没中" in res:
            score["lost"] += 1
        else:
            score["pending"] += 1
        p = r["prize_display"]
        score["by_prize"][p] = score["by_prize"].get(p, 0) + 1
    return merged, score


def apply_overrides(key, merged, overrides):
    """查通知定性覆盖，与 Windows board_preprocess.apply_overrides 同口径。

    exclude=查无通知且没参加成功，不计入参加数；lost=通知确认未中。
    按台+房名包含+开奖分钟匹配，原始日志不改。直读回退必须套，
    否则云端战绩与 Windows 预处理对不上（2026-12-19 探活异常）。
    """
    if not isinstance(overrides, list) or not merged:
        return merged, None
    out = []
    for r in merged:
        hit = None
        for o in overrides:
            if not isinstance(o, dict) or o.get("device") != key:
                continue
            if str(o.get("draw_minute") or "") != str(r.get("draw_at") or "")[:16]:
                continue
            if str(o.get("room_contains") or "") not in str(r.get("room") or ""):
                continue
            hit = o
            break
        if hit and hit.get("action") == "exclude":
            continue
        if hit and hit.get("action") == "lost":
            r = dict(r)
            r["result"] = "未中奖（通知确认）"
            r["confirmed"] = True
            r["unconfirmed_shot"] = None
        out.append(r)
    if len(out) == len(merged) and all(
            str(r.get("result") or "") != "未中奖（通知确认）" for r in out):
        return merged, None
    merged2, score = merge_and_score(out, [])
    return merged2, score


def parse_overrides(frame):
    if not frame or frame[0] != "ok" or not frame[1]:
        return None
    try:
        data = json.loads(base64.b64decode(frame[1]).decode("utf-8", "replace"))
    except Exception:
        return None
    return data if isinstance(data, list) else None


def normalize_no_today_record(dev, today, fetched_dt):
    """整天没跑的台：今日 actions 文件不存在是正常状态，不是读不到。

    证据须齐：今日记录未读全 + status 停在今天之前 + 状态写明程序
    已结束（或小米显示已归还 original）。满足时今日就是 0 轮，
    today_complete=True、战绩清零，不拿昨日 stats 冒充今日，
    也不再报「今日记录还没读到/今日数不完整」。
    """
    if dev.get("today_complete"):
        return dev
    status = dev.get("status") or {}
    ts_dt = parse_iso(status.get("ts"))
    if not ts_dt or ts_dt.strftime("%Y%m%d") >= today:
        return dev
    ended, _evidence = runner_ended_evidence(status)
    rs = dev.get("run_state") or {}
    returned = rs.get("profile") == "original" and rs.get("desired_profile") != "draw"
    if not ended and not returned:
        return dev
    dev["today_rounds"] = []
    dev["today_missed"] = 0
    dev["merged_rounds"] = []
    dev["score"] = {"joined": 0, "confirmed": 0, "unknown": 0, "won": 0,
                    "lost": 0, "pending": 0, "by_prize": {}}
    dev["today_complete"] = True
    dev["actions_date"] = today
    dev["actions_fetched_at"] = iso(fetched_dt)
    dev["actions_error"] = None
    return dev


def build_devices(frames, fetched_dt, today, actions_cache, shot_sink=None):
    """frames: {(device,kind): (state,payload)}，逐台逐项隔离，缺帧只影响该项。

    shot_sink 收集匹配上的截图内部记录，供后台线程增量读取；不进快照。
    """
    devices = {}
    overrides = parse_overrides(frames.get(("board", "overrides")))
    for key, label, _root in DEVICES:
        s_frame = frames.get((key, "status"))
        a_frame = frames.get((key, "actions"))
        dev = {"key": key, "label": label, "fetched_at": iso(fetched_dt),
               "last_success_at": iso(fetched_dt), "source_ts": None,
               "error": None, "error_category": None, "status": None,
               "today_rounds": [], "today_missed": 0, "today_complete": False,
               "actions_date": today, "actions_fetched_at": None,
               "actions_error": None, "status_age_secs": None, "alive": False,
               "runner_ended": None, "stopped_evidence": None,
               "guard_shot": None, "run_state": None, "no_record": False,
               "merged_rounds": [], "score": None}
        if not s_frame or s_frame[0] != "ok":
            a_missing = not a_frame or a_frame[0] != "ok"
            dev["no_record"] = bool(a_missing)
            dev["error"] = ("%s暂无记录/未开始" % label) if a_missing else \
                "没有读到%s的状态记录，当前状态未知" % label
            dev["error_category"] = "no_record" if a_missing else "status_missing"
        else:
            try:
                status = json.loads(base64.b64decode(s_frame[1]).decode("utf-8", "replace"))
                dev["status"] = status
                ts_dt = parse_iso(status.get("ts"))
                dev["source_ts"] = status.get("ts")
                age = int((fetched_dt - ts_dt).total_seconds()) if ts_dt else None
                dev["status_age_secs"] = age
                dev["alive"] = age is not None and -STALE_SECS <= age <= STALE_SECS
                err, ended, evidence = device_error(label, status, age)
                dev["error"] = err
                dev["error_category"] = "stale" if err and age is not None and age > STALE_SECS else (
                    "clock_skew" if err and age is not None and age < -STALE_SECS else
                    "status_time_missing" if err else None)
                dev["runner_ended"] = ended
                dev["stopped_evidence"] = evidence
            except Exception:
                dev["error"] = "%s的状态记录读不懂，当前状态未知" % label
                dev["error_category"] = "status_parse"
        parsed = None
        try:
            parsed = parse_actions(a_frame, key)
        except Exception:
            parsed = None
        if parsed is not None:
            (dev["today_rounds"], dev["today_missed"], shots,
             ushshots, guard_rounds) = parsed
            used_shots = set()
            matched = attach_shots_to_rounds(dev["today_rounds"], shots, used_shots)
            matched += attach_shots_to_rounds(guard_rounds, shots, set())
            # 状态不明轮次只在 status.stats.rounds 里（today_rounds 没有）；
            # 未确认轮不贴成功截图，页面显示状态不明/暂无成功截图。
            stats_rounds = ((dev.get("status") or {}).get("stats") or {}).get("rounds") or []
            # 与 today_rounds 重复的轮次允许贴同一张（本就是同一轮）。
            matched += attach_shots_to_rounds(stats_rounds, shots, set())
            used_us = set()
            matched += attach_unconfirmed_shots(guard_rounds, ushshots, used_us)
            matched += attach_unconfirmed_shots(stats_rounds, ushshots, set(used_us))
            matched += attach_unconfirmed_shots(dev["today_rounds"], ushshots, set(used_us))
            if shot_sink is not None:
                shot_sink.extend(matched)
            # 直读回退与预处理同口径：合并轮次+战绩，未确认轮不贴成功图。
            dev["merged_rounds"], dev["score"] = merge_and_score(
                dev["today_rounds"], stats_rounds, guard_rounds)
            _m, _s = apply_overrides(key, dev["merged_rounds"], overrides)
            if _s is not None:
                dev["merged_rounds"], dev["score"] = _m, _s
            # 当前守房那一轮的核验成功截图贴到设备卡；未确认不贴。
            guard = (dev.get("status") or {}).get("guard") or {}
            draw_epoch = guard.get("draw_epoch")
            if guard.get("room") and draw_epoch:
                try:
                    draw_dt = datetime.datetime.fromtimestamp(
                        float(draw_epoch), TZ)
                except Exception:
                    draw_dt = None
                guard_shot = None if guard.get("confirmed") is False else match_shot(
                    shots, guard.get("room"), draw_dt)
                dev["guard_shot"] = public_shot(guard_shot)
                if guard_shot and shot_sink is not None:
                    shot_sink.append(guard_shot)
            dev["today_complete"] = True
            dev["actions_fetched_at"] = iso(fetched_dt)
            actions_cache[key] = {
                "date": today, "rounds": dev["today_rounds"],
                "missed": dev["today_missed"],
                "fetched_at": dev["actions_fetched_at"]}
        else:
            cached = actions_cache.get(key) or {}
            if cached.get("date") == today:
                dev["today_rounds"] = cached.get("rounds") or []
                dev["today_missed"] = cached.get("missed") or 0
                dev["actions_fetched_at"] = cached.get("fetched_at")
                dev["actions_error"] = "今日记录这次没读到，下面是上次读到的"
                stats_rounds = ((dev.get("status") or {}).get("stats") or {}).get("rounds") or []
                dev["merged_rounds"], dev["score"] = merge_and_score(
                    dev["today_rounds"], stats_rounds)
                _m, _s = apply_overrides(key, dev["merged_rounds"], overrides)
                if _s is not None:
                    dev["merged_rounds"], dev["score"] = _m, _s
            else:
                dev["actions_error"] = "今日记录这次没读到，今日数不完整"
        if key == "xiaomi":
            dev["run_state"] = parse_run_state(frames.get((key, "profile")))
        normalize_no_today_record(dev, today, fetched_dt)
        devices[key] = dev
    return devices


def fetch_preprocessed(today, fetched_dt, shot_sink):
    """优先读 Windows 预处理 board-data.json（2026-12-18 用户要求记录先整理）。

    读不到/过期（>90秒）/日期不对返回 None，调用方回退直读逻辑。
    返回 devices（与 build_devices 同形），截图内部路径只进 shot_sink。
    """
    ps = ("try{[Console]::Out.WriteLine([Convert]::ToBase64String("
          "[IO.File]::ReadAllBytes('C:\\fudai-board\\board-data.json')))}"
          "catch{[Console]::Out.WriteLine('MISSING')}")
    enc = base64.b64encode(ps.encode("utf-16le")).decode()
    try:
        # 通道慢时连接就要十几秒，20 秒会误判预处理读不到而掉直读回退
        # （2026-12-19）；放宽到 45 秒，仍读不到才回退。
        proc = subprocess.run(SSH + ["powershell", "-NoProfile",
                                     "-EncodedCommand", enc],
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              timeout=45)
        lines = proc.stdout.decode("ascii", "ignore").strip().splitlines()
        if not lines or lines[0] == "MISSING":
            return None
        data = json.loads(base64.b64decode(lines[0]).decode("utf-8", "replace"))
    except Exception:
        return None
    gen = parse_iso(data.get("generated_at"))
    if data.get("schema") != "board-data-1" or data.get("date") != today or not gen:
        return None
    prize_situation = data.get("prize_situation") if isinstance(
        data.get("prize_situation"), dict) else None
    valid_rooms = data.get("valid_rooms") if isinstance(
        data.get("valid_rooms"), dict) else None
    history_calendar = data.get("history_calendar") if isinstance(
        data.get("history_calendar"), dict) else None
    if abs((fetched_dt - gen).total_seconds()) > 90:
        return None
    devices = {}
    for key, label, _root in DEVICES:
        src = (data.get("devices") or {}).get(key)
        if not isinstance(src, dict):
            src = {"status": None, "today_rounds": [], "today_missed": 0,
                   "today_complete": False, "merged_rounds": [], "score": None,
                   "run_state": None, "guard_shot": None}
        status = src.get("status")
        dev = {"key": key, "label": label, "fetched_at": iso(fetched_dt),
               "last_success_at": iso(fetched_dt), "source_ts": None,
               "error": None, "error_category": None, "status": status,
               "today_rounds": src.get("today_rounds") or [],
               "today_missed": src.get("today_missed") or 0,
               "today_complete": bool(src.get("today_complete")),
               "actions_date": today,
               "actions_fetched_at": iso(gen) if src.get("today_complete") else None,
               "actions_error": None if src.get("today_complete")
               else "今日记录这次没读全",
               "status_age_secs": None, "alive": False,
               "runner_ended": None, "stopped_evidence": None,
               "guard_shot": None, "run_state": src.get("run_state"),
               "merged_rounds": src.get("merged_rounds") or [], "no_record": False,
               "score": src.get("score"), "preprocessed_at": data.get("generated_at")}
        if not status:
            dev["no_record"] = not dev["today_rounds"]
            dev["error"] = ("%s暂无记录/未开始" % label) if dev["no_record"] else \
                "没有读到%s的状态记录，当前状态未知" % label
            dev["error_category"] = "no_record" if dev["no_record"] else "status_missing"
        else:
            ts_dt = parse_iso(status.get("ts"))
            dev["source_ts"] = status.get("ts")
            age = int((fetched_dt - ts_dt).total_seconds()) if ts_dt else None
            dev["status_age_secs"] = age
            dev["alive"] = age is not None and -STALE_SECS <= age <= STALE_SECS
            err, ended, evidence = device_error(label, status, age)
            dev["error"], dev["runner_ended"], dev["stopped_evidence"] = err, ended, evidence
            dev["error_category"] = "stale" if err and age is not None and age > STALE_SECS else None
        # 截图：预处理已匹配好，这里只登记后台读取并换成公开形。
        seen_shots = set()
        for rounds in (dev["today_rounds"], dev["merged_rounds"],
                       ((status or {}).get("stats") or {}).get("rounds") or []):
            for r in rounds:
                if r.get("confirmed") is False:
                    r["shot"] = None
                else:
                    r["unconfirmed_shot"] = None
                    s = r.get("shot")
                    if s and s.get("path"):
                        if s["id"] not in seen_shots:
                            seen_shots.add(s["id"])
                            shot_sink.append({"id": s["id"], "path": s["path"],
                                              "ts": s.get("ts")})
                        r["shot"] = {"id": s["id"], "ts": s.get("ts"),
                                     "available": shot_available(s["id"])}
                if r.get("confirmed") is False:
                    us = r.get("unconfirmed_shot")
                    if us and us.get("path"):
                        if us["id"] not in seen_shots:
                            seen_shots.add(us["id"])
                            shot_sink.append({"id": us["id"], "path": us["path"],
                                              "ts": us.get("ts")})
                        r["unconfirmed_shot"] = {
                            "id": us["id"], "ts": us.get("ts"),
                            "available": shot_available(us["id"])}
        gs = src.get("guard_shot")
        if ((status or {}).get("guard") or {}).get("confirmed") is False:
            gs = None
        if gs and gs.get("path"):
            if gs["id"] not in seen_shots:
                shot_sink.append({"id": gs["id"], "path": gs["path"], "ts": gs.get("ts")})
            dev["guard_shot"] = {"id": gs["id"], "ts": gs.get("ts"),
                                 "available": shot_available(gs["id"])}
        normalize_no_today_record(dev, today, fetched_dt)
        devices[key] = dev
    return devices, prize_situation, valid_rooms, history_calendar


def cloud_snapshot(last_good, snapshot_dt, err):
    """Windows 读不到时用云端应急记录兜底；新鲜度按云端记录时间，不按写快照时间。"""
    try:
        with open(CLOUD, encoding="utf-8") as f:
            c = json.load(f)
        ts_dt = parse_iso(c["ts"])
        if not ts_dt:
            return None
        age = int((snapshot_dt - ts_dt).total_seconds())
        if age > 900:
            return None
    except Exception:
        return None
    status = {"ts": c["ts"], "room": c.get("room"), "doing": c.get("doing"),
              "last": c.get("last"), "guard": c.get("guard"),
              "queue": c.get("queue") or [], "mode": "cloud", "source": "cloud"}
    hw_err, ended, evidence = device_error("华为", status, age)
    hw = {"key": "huawei", "label": "华为", "fetched_at": c["ts"],
          "last_success_at": c["ts"], "source_ts": c["ts"],
          "error": hw_err, "error_category": "stale" if hw_err else None,
          "status": status, "today_rounds": c.get("today_rounds") or [],
          "today_missed": 0, "today_complete": False,
          "actions_date": snapshot_dt.strftime("%Y%m%d"),
          "actions_fetched_at": c["ts"],
          "actions_error": "云端应急时段的今日记录，不是全天总数",
          "status_age_secs": age, "alive": -STALE_SECS <= age <= STALE_SECS,
          "runner_ended": ended, "stopped_evidence": evidence, "source": "cloud",
          "guard_shot": None}
    xm = {}
    if last_good:
        xm = dict((last_good.get("devices") or {}).get("xiaomi") or {})
    if not xm:
        xm = {"key": "xiaomi", "label": "小米", "status": None,
              "today_rounds": [], "today_missed": 0, "source_ts": None,
              "fetched_at": None, "last_success_at": None, "guard_shot": None}
    # Windows 读不到只证明看板读不到，不证明小米停抽/拔电。
    xm.update({"alive": False,
               "error": "Windows 记录读不到，小米当前状态未知；下面是最后读到的记录",
               "error_category": "windows_unreachable"})
    ip = {}
    if last_good:
        ip = dict((last_good.get("devices") or {}).get("iphone") or {})
    if not ip:
        ip = {"key": "iphone", "label": "iPhone", "status": None,
              "today_rounds": [], "today_missed": 0, "source_ts": None,
              "fetched_at": None, "last_success_at": None, "guard_shot": None,
              "no_record": True}
    ip.update({"alive": False,
               "error": "Windows 记录读不到，iPhone 当前状态未知；下面是最后读到的记录",
               "error_category": "windows_unreachable"})
    last_windows = (last_good or {}).get("last_windows_success_at") or \
        (last_good or {}).get("fetched_at")
    return {"schema_version": 2, "board_task": "看板1217",
            "fetched_at": c["ts"], "snapshot_at": iso(snapshot_dt),
            "last_attempt_at": iso(snapshot_dt),
            "last_success_at": c["ts"],
            "last_windows_success_at": last_windows,
            "consecutive_failures": ((last_good or {}).get("consecutive_failures") or 0) + 1,
            "error": "Windows 记录读不到，正在用云端应急记录",
            "error_category": getattr(err, "category", "windows_unreachable"),
            "status": status, "today_rounds": hw["today_rounds"],
            "today_missed": 0, "devices": {"huawei": hw, "xiaomi": xm, "iphone": ip},
            "prize_situation": (last_good or {}).get("prize_situation"),
            "valid_rooms": (last_good or {}).get("valid_rooms"),
            "history_calendar": (last_good or {}).get("history_calendar"),
            "source": "cloud", "windows_error": getattr(err, "message", str(err))}


def failure_snapshot(last_good, snapshot_dt, err, failures):
    """失败时保留旧数据但不刷新 fetched_at，让页面能如实算停更时长。"""
    if last_good:
        snap = dict(last_good)
        # 整份旧缓存跨日：昨天的今日统计不得沿用为今日，只保留并标明日期。
        today = snapshot_dt.strftime("%Y%m%d")
        devices = {}
        for key, dev in (snap.get("devices") or {}).items():
            dev = dict(dev)
            if dev.get("actions_date") and dev.get("actions_date") != today:
                dev["today_complete"] = False
                dev["actions_error"] = (
                    "今日记录还没读到；旧统计是 %s 读到的，不是今天的"
                    % (dev.get("actions_fetched_at") or dev.get("actions_date")))
            devices[key] = dev
        if devices:
            snap["devices"] = devices
        snap.update({
            "schema_version": 2, "board_task": "看板1217",
            "snapshot_at": iso(snapshot_dt),
            "last_attempt_at": iso(snapshot_dt),
            "consecutive_failures": failures,
            "error": "%s；下面是最后读到的记录" % err.message,
            "error_category": err.category,
            "source": last_good.get("source") or "last_good",
        })
        # fetched_at / devices.*.fetched_at / source_ts 保持原样。
        return snap
    return {"schema_version": 2, "board_task": "看板1217",
            "fetched_at": None, "snapshot_at": iso(snapshot_dt),
            "last_attempt_at": iso(snapshot_dt), "last_success_at": None,
            "last_windows_success_at": None, "consecutive_failures": failures,
            "error": err.message, "error_category": err.category,
            "status": None, "today_rounds": [], "today_missed": 0,
            "devices": {}, "source": "none"}


def write_atomic(data):
    refresh_snapshot_shots(data)
    body = json.dumps(data, ensure_ascii=False).encode("utf-8")
    digest = hashlib.sha256(body).hexdigest()
    ok = True
    for out in (OUT, OUT2):
        try:
            os.makedirs(os.path.dirname(out), exist_ok=True)
            tmp = out + ".tmp"
            with open(tmp, "wb") as f:
                f.write(body)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, out)
            with open(out, "rb") as f:
                if hashlib.sha256(f.read()).hexdigest() != digest:
                    ok = False
                    print("write verify mismatch", out, flush=True)
        except Exception as e:
            ok = False
            print("write fail", out, type(e).__name__, flush=True)
    return ok


def load_last_good():
    for path in (OUT, OUT2):
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict) and data.get("devices"):
                return data
        except Exception:
            continue
    return None


def seed_actions_cache(last_good, today):
    cache = {}
    for key, dev in ((last_good or {}).get("devices") or {}).items():
        if dev.get("actions_date") == today and dev.get("today_complete"):
            cache[key] = {"date": today, "rounds": dev.get("today_rounds") or [],
                          "missed": dev.get("today_missed") or 0,
                          "fetched_at": dev.get("actions_fetched_at")}
    return cache


def main():
    lock_fd = open(LOCK, "w")
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print(iso(now_dt()), "another board poller is running; exit", flush=True)
        return 75
    last_good = load_last_good()
    failures = int((last_good or {}).get("consecutive_failures") or 0)
    actions_cache = seed_actions_cache(last_good, now_dt().strftime("%Y%m%d"))
    start_shot_worker()
    last_fetch_epoch = trigger_mtime()
    gated_logged = False
    while True:
        attempt_dt = now_dt()
        if not is_golden(attempt_dt) and trigger_mtime() <= last_fetch_epoch:
            if not gated_logged:
                print(iso(attempt_dt), "off-golden auto refresh skipped; "
                      "manual refresh only", flush=True)
                gated_logged = True
            time.sleep(5)
            continue
        gated_logged = False
        last_fetch_epoch = time.time()
        today = attempt_dt.strftime("%Y%m%d")
        try:
            fetched_dt = now_dt()
            shot_sink = []
            _pre = fetch_preprocessed(today, fetched_dt, shot_sink)
            devices, prize_situation, valid_rooms, history_calendar = _pre if _pre is not None else (None, None, None, None)
            if devices is not None:
                fetched = {"duration_ms": 0, "payload_bytes": 0,
                           "partial_actions": not all(
                               d["today_complete"] for d in devices.values())}
                print(iso(attempt_dt), "preprocessed", flush=True)
            else:
                fetched = run_fetch(today)
                fetched_dt = now_dt()
                shot_sink = []
                devices = build_devices(fetched["frames"], fetched_dt, today,
                                        actions_cache, shot_sink)
                prize_situation = {"available": False, "items": [],
                                   "period_label": None}
                valid_rooms = {"available": False, "items": []}
                history_calendar = {"available": False, "days": {}}
            # 截图后台增量读，状态快照不等它。
            enqueue_shots(shot_sink)
            hw = devices["huawei"]
            # 暂无记录的台（如 iPhone 未开始）不算采集不完整。
            actions_partial = fetched["partial_actions"] and not all(
                d["today_complete"] or d.get("no_record") for d in devices.values())
            status_partial = not all(
                d["status"] or d.get("no_record") for d in devices.values())
            partial = actions_partial or status_partial
            snap = {"schema_version": 2, "board_task": "看板1217",
                    "fetched_at": iso(fetched_dt), "snapshot_at": iso(fetched_dt),
                    "last_attempt_at": iso(attempt_dt),
                    "last_success_at": iso(fetched_dt),
                    "last_windows_success_at": iso(fetched_dt),
                    "consecutive_failures": 0,
                    "fetch_duration_ms": fetched["duration_ms"],
                    "fetch_payload_bytes": fetched["payload_bytes"],
                    "partial": partial,
                    # 全局错误只说采集层：单台停更是每台自己的 error，
                    # 不冒充 Windows 整体失联。
                    "error": ("今日记录这次没读全，状态是新的" if actions_partial else
                              "有一台的状态记录没读到" if status_partial else None),
                    "error_category": ("actions_partial" if actions_partial else
                                       "status_partial" if status_partial else None),
                    "status": hw["status"], "today_rounds": hw["today_rounds"],
                    "today_missed": hw["today_missed"], "devices": devices,
                    "prize_situation": prize_situation,
                    "valid_rooms": valid_rooms,
                    "history_calendar": history_calendar,
                    "source": "windows"}
            last_good = snap
            failures = 0
            write_atomic(snap)
            print(iso(attempt_dt), "ok",
                  {k: (v["status"] or {}).get("ts") for k, v in devices.items()},
                  "rounds", {k: len(v["today_rounds"]) for k, v in devices.items()},
                  "duration_ms", fetched["duration_ms"],
                  "payload_bytes", fetched["payload_bytes"],
                  "partial", partial, flush=True)
            time.sleep(25)
        except FetchError as e:
            failures += 1
            snapshot_dt = now_dt()
            cs = cloud_snapshot(last_good, snapshot_dt, e)
            if cs:
                # 云端兜底不冒充 Windows 成功；保留 last_good 的 Windows 今日缓存。
                write_atomic(cs)
                print(iso(attempt_dt), "cloud fallback", cs["status"]["ts"],
                      "category", e.category, "duration_ms", e.duration_ms,
                      "failures", failures, flush=True)
            else:
                snap = failure_snapshot(last_good, snapshot_dt, e, failures)
                write_atomic(snap)
                print(iso(attempt_dt), "FAIL", e.category,
                      "duration_ms", e.duration_ms,
                      "payload_bytes", e.payload_bytes,
                      "failures", failures, flush=True)
            time.sleep(min(5 * (2 ** min(failures - 1, 3)), 30))
        except Exception as e:  # 采集程序自身异常也不能静默死掉
            failures += 1
            err = FetchError("poller_error", "看板采集程序出错，正在重试")
            write_atomic(failure_snapshot(last_good, now_dt(), err, failures))
            print(iso(attempt_dt), "FAIL poller_error", type(e).__name__,
                  "failures", failures, flush=True)
            time.sleep(10)


if __name__ == "__main__":
    raise SystemExit(main())
