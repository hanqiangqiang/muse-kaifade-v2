# -*- coding: utf-8 -*-
"""设备唯一操作权(2026-12-15四家审查汇总): 同一时间只许一个程序操作手机。

协议(所有操作手机的程序共用, 含凌晨查通知的外部执行者):
- 锁文件 C:\\fudai\\state\\device_lock.json, 字段 owner/pid/task_id/started_at/
  heartbeat_at/lease_expiry/guard_state/maintenance_deadline。
- 持锁者每5秒续心跳; 连续20秒无心跳才进入待接管检查, 先确认原进程已死
  且不在守房, 才能接管。锁过期绝不自动释放守房状态。
- 守房中(已参加/可能已参加)或队列下一轮开奖在360秒内, 查通知/维护不抢,
  最多等180秒, 拿不到就取消本次, 延后重排。
- 维护持锁最长180秒, 超时必须释放并告警, 不得为了回收锁强行结束守房。
"""
import json, os, subprocess, time, uuid

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATE_DIR = os.path.join(ROOT, "state")
LOCK_PATH = os.path.join(STATE_DIR, "device_lock.json")
STATUS_PATH = os.path.join(STATE_DIR, "status-now.json")
HEARTBEAT_S = 5
STALE_S = 20
LEASE_S = 60
MAINT_MAX_S = 180
WAIT_MAX_S = 180
GUARD_PROTECT_S = 360  # 队列开奖330-360秒内不抢(返房提前300+60)


def _atomic_write(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
        f.flush(); os.fsync(f.fileno())
    os.replace(tmp, path)


def read_lock(path=LOCK_PATH):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def _process_create_epoch(pid):
    """Windows进程创建时间(epoch秒); 查不到返回None。"""
    try:
        import ctypes
        from ctypes import wintypes
        k = ctypes.windll.kernel32
        h = k.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return None
        try:
            c, e, kern, user = (wintypes.FILETIME() for _ in range(4))
            if not k.GetProcessTimes(h, ctypes.byref(c), ctypes.byref(e),
                                     ctypes.byref(kern), ctypes.byref(user)):
                return None
            ticks = (c.dwHighDateTime << 32) | c.dwLowDateTime
            return ticks / 1e7 - 11644473600  # FILETIME -> epoch
        finally:
            k.CloseHandle(h)
    except Exception:
        return None


def pid_alive(pid, started_at=None):
    """持锁进程是否还活着。2026-12-16实测PID复用: 小米runner pid9252
    死后被SecurityHealthService.exe复用, 只查PID存在会永远误判活着、
    看门狗永不接管。须同时满足: 映像名是python/pythonw, 且(给了
    started_at时)进程创建时间不晚于持锁时间+120秒。"""
    try:
        pid = int(pid)
    except Exception:
        return False
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            r = subprocess.run(["tasklist", "/FI", f"PID eq {pid}",
                                "/FO", "CSV", "/NH"],
                               capture_output=True, timeout=10)
            import csv, io
            rows = list(csv.reader(io.StringIO(
                r.stdout.decode(errors="replace"))))
            alive = any(len(row) >= 2 and row[1].strip() == str(pid)
                        and row[0].strip().lower() in
                        ("python.exe", "pythonw.exe") for row in rows)
            if not alive:
                return False
            if started_at:
                created = _process_create_epoch(pid)
                if created and created > float(started_at) + 120:
                    return False  # PID已被新进程复用
            return True
        except Exception:
            return True  # 查不清就不接管, 防双写
    try:
        os.kill(pid, 0); return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except Exception:
        return False


def guard_block(now=None, status_path=STATUS_PATH):
    """守房/临近开奖保护: 返回 (是否禁止维护抢占, 原因)。
    guard开奖未到、doing含守房且状态新鲜、队列下一轮<=360秒, 都禁止。"""
    now = now or time.time()
    path = os.path.join(os.path.dirname(status_path), "possibly_joined.json")
    try:
        with open(path, encoding="utf-8") as fh: pj = json.load(fh)
        if pj.get("state") == "unknown" or pj.get("draw_epoch", 0) > now:
            return True, "可能参加，守房保护"
    except FileNotFoundError: pass
    except Exception: return True, "可能参加记录不可读"
    try:
        with open(status_path, encoding="utf-8") as f:
            s = json.load(f)
    except Exception:
        return False, ""
    g = s.get("guard")
    if g and g.get("state") == "unknown": return True, "守房结束时间未知"
    if g and g.get("draw_epoch", 0) > now - 60:
        return True, f"守房中({g.get('room')}, 开奖{int(g.get('draw_epoch',0)-now)}秒后)"
    if "守房" in str(s.get("doing", "")):
        try:
            import datetime
            ts = datetime.datetime.fromisoformat(s["ts"]).timestamp()
            if now - ts < 240:
                return True, "状态显示守房且新鲜"
        except Exception:
            pass
    for q in s.get("queue") or []:
        if q.get("draw", 0) - now <= GUARD_PROTECT_S and q.get("draw", 0) > now - 60:
            return True, f"队列临近开奖({q.get('room')}, {int(q['draw']-now)}秒后)"
    return False, ""


def acquire_decision(lock, owner, pid, now, guard_blocked, maintenance=False):
    """纯函数可单测: 返回 (可否拿锁, 原因)。"""
    if maintenance and guard_blocked:
        return False, "守房/临近开奖保护, 维护不抢"
    if not lock:
        return True, "无锁"
    if lock.get("pid") == pid and lock.get("owner") == owner:
        return True, "本进程已持锁"
    age = now - float(lock.get("heartbeat_at") or 0)
    if age <= STALE_S:
        return False, f"{lock.get('owner')}持锁中(心跳{age:.0f}秒前)"
    # 心跳过期: 原进程还活着就不接管; 守房状态不因锁过期释放
    if pid_alive(lock.get("pid"), lock.get("started_at")):
        return False, f"{lock.get('owner')}心跳过期但进程仍在, 不接管"
    if lock.get("guard_state") and owner != "runner":
        return False, "原持锁者在守房, 锁过期不释放守房, 只有runner可接管续守"
    return True, "原持锁进程已死且非守房(或runner接管续守)"


class DeviceLock:
    def __init__(self, owner, maintenance=False, path=LOCK_PATH, status_path=STATUS_PATH):
        self.owner = owner
        self.maintenance = maintenance
        self.path = path
        self.status_path = status_path
        self.pid = os.getpid()
        self.task_id = uuid.uuid4().hex[:12]
        self.started_at = None
        self._last_beat = 0
        self.held = False

    def _write(self, guard_state=None):
        now = time.time()
        obj = {"owner": self.owner, "pid": self.pid, "task_id": self.task_id,
               "started_at": self.started_at or now, "heartbeat_at": now,
               "lease_expiry": now + LEASE_S, "guard_state": guard_state,
               "maintenance_deadline": (self.started_at + MAINT_MAX_S)
               if (self.maintenance and self.started_at) else None}
        _atomic_write(self.path, obj)
        self._last_beat = now
        return obj

    def acquire(self, wait_s=0, guard_state=None):
        """wait_s内轮询等待(查通知最多180秒), 拿不到返回(False,原因)取消本次。"""
        deadline = time.time() + max(0, min(wait_s, WAIT_MAX_S))
        while True:
            now = time.time()
            blocked, breason = guard_block(now, self.status_path)
            ok, reason = acquire_decision(read_lock(self.path), self.owner,
                                          self.pid, now, blocked, self.maintenance)
            if ok:
                self.started_at = now
                self._write(guard_state)
                self.held = True
                return True, reason
            if time.time() >= deadline:
                return False, breason if (self.maintenance and blocked) else reason
            time.sleep(5)

    def heartbeat(self, guard_state=None, force=False):
        if not self.held:
            return False
        now = time.time()
        if self.maintenance and self.started_at and now - self.started_at > MAINT_MAX_S:
            self.release()
            return False  # 维护超时释放, 调用方必须停手并告警
        if force or now - self._last_beat >= HEARTBEAT_S:
            cur = read_lock(self.path)
            if cur and cur.get("task_id") not in (None, self.task_id) \
                    and now - float(cur.get("heartbeat_at") or 0) <= STALE_S:
                self.held = False
                return False  # 已被别人接管, 立刻停手防双写
            self._write(guard_state)
        return True

    def release(self):
        if self.held:
            cur = read_lock(self.path)
            if cur and cur.get("task_id") == self.task_id:
                try:
                    os.remove(self.path)
                except Exception:
                    pass
        self.held = False
