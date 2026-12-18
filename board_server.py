#!/usr/bin/env python3
# 手机抽奖看板（Windows 本地版）：只读本地福袋记录，起一个小网页服务，
# 用户手机经 Tailscale 访问。云端看板保留兜底，两边同口径：
# 双台卡 + 右侧共享「发现未参加」+ 底部今日记录，停更超 3 分钟红字，
# 每台数据时间分开标，奖品清洗只留奖品名、读不清直说「奖品没读清」。
# 只读：不操作手机、不改抽奖程序和配置。
import datetime, json, os, re, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = 8770
TZ = datetime.timezone(datetime.timedelta(hours=8))
DEVICES = [("huawei", "华为", r"C:\fudai"), ("xiaomi", "小米", r"C:\fudai-xiaomi")]
LOG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "board.log")
_ACTIONS_CACHE = {}
_ACTIONS_LOCK = threading.Lock()

def log(msg):
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(datetime.datetime.now(TZ).isoformat(timespec="seconds") + " " + msg + "\n")
    except Exception:
        pass

# ---- 清洗口径：与云端看板 server/src/actions.ts 一致 ----
RAW_MARKERS = ["mode=", "轮次[", "[{", "{'", '{"', "[", "]",
               "'room'", "'prize'", "'draw_at'", "True", "False", "None"]
NON_ROOM = {"汇总", "列表页", "直播列表", "直播列表页", "首页", "关注页",
            "推荐页", "桌面", "未知", "无"}
PRIZE_RAW = ["福袋奖品", "成功参与", "后开奖", "免费购", "【"]

def plain_head(text):
    cut = len(text)
    for m in RAW_MARKERS:
        i = text.find(m)
        if 0 <= i < cut:
            cut = i
    return re.sub(r"[\s,，、:：;；'\"]+$", "", text[:cut]).strip()

def clean_note(text):
    if not text:
        return None
    head = plain_head(str(text).strip())
    return head if len(head) >= 2 else None

def clean_doing(text):
    if not text:
        return None
    t = str(text).strip()
    if not t:
        return None
    if re.search(r"runner", t, re.I):
        return "抽奖程序已结束" if "结束" in t else None
    head = plain_head(t)
    if head:
        return head
    return "抽奖程序已结束" if "结束" in t else None

def strip_unclosed_paren(name):
    cut = re.sub(r"[（(][^）)]*$", "", name).strip()
    return cut or name

def clean_room(room):
    if not room:
        return None
    t = str(room).strip()
    if not t or t in NON_ROOM:
        return None
    if any(m in t for m in RAW_MARKERS):
        return None
    return strip_unclosed_paren(t)

def clean_round_room(room):
    t = strip_unclosed_paren(re.sub(r"(?:\.{2,}|…+)\s*$", "", str(room).strip()).strip())
    if not t:
        return str(room).strip()
    if any(m in t for m in RAW_MARKERS):
        return plain_head(t) or t
    return t

def clean_prize(prize):
    t = str(prize).strip()
    if not any(m in t for m in PRIZE_RAW):
        return t
    rest = t.replace("福袋奖品", " ")
    rest = re.sub(r"[（(][^（）()]*[）)]", " ", rest)
    rest = re.sub(r"[\d.]+\s*万?人[^／/]*?成功参与", " ", rest)
    rest = re.sub(r"\d{1,2}\s*[:：]\s*\d{2}\s*后开奖", " ", rest)
    rest = re.sub(r"【[^】]*】", " ", rest)
    rest = re.sub(r"【[^】]*$", " ", rest)
    rest = rest.replace("官方正品", " ").replace("／", " ").replace("/", " ")
    rest = re.sub(r"\s+", " ", rest).strip()
    rest = re.sub(r"^[\s·,，、:：;；\-）)】]+|[\s·,，、:：;；\-（(【]+$", "", rest)
    return rest if rest else "奖品没读清"

def bare_result(result):
    if not result:
        return None
    i = str(result).rfind("结果:")
    return str(result)[i + 3:].strip() if i >= 0 else str(result)

def result_text(result, confirmed=True):
    """白名单：只认 runner 明确确认格式；否定/不确定/空/未知一律结果待查。

    实测确认格式：未中奖（弹窗读到）。中奖确认同构：中奖（弹窗读到）/
    已中奖（弹窗读到）/中奖了（弹窗读到）。含中奖字样的任意句不算中奖。
    """
    text = str(result or "").strip()
    if re.fullmatch(r"未中奖[（(]弹窗读到[）)]", text):
        return "未中奖"
    if re.fullmatch(r"(已)?中奖了?[（(]弹窗读到[）)]", text):
        return "中奖了"
    return "结果待查"

def is_iphone_prize(prize):
    """默认 iPhone 口径：iPhone/苹果+型号入选，iPad/手机壳等配件排除。"""
    t = re.sub(r"\s+", "", str(prize or "")).lower()
    if any(x in t for x in ("ipad", "手机壳", "保护壳", "保护套", "耳机", "手环", "macbook")):
        return False
    if "iphone" in t:
        return True
    return bool(re.search(r"苹果\d", t) or re.search(r"苹果(duo|air|pro|max)", t))

def marker_text(v):
    return v.strip() if isinstance(v, str) and v.strip() else None

def claim_of(q):
    for k in ("claimed_by", "claim_by", "claim_device", "assigned_to", "assignee", "owner"):
        m = marker_text(q.get(k))
        if m:
            return m
    return None

def hms_of_ms(ms):
    return datetime.datetime.fromtimestamp(ms / 1000, TZ).strftime("%H:%M:%S")

def parse_iso(s):
    try:
        return datetime.datetime.fromisoformat(str(s))
    except Exception:
        return None

# ---- 读一台手机的本地记录 ----
def device_board(key, label, root, now):
    dev = {"key": key, "label": label, "hasData": False, "sourceTs": None,
           "sourceHms": None, "fetchedAt": None, "room": None, "doing": None,
           "last": None, "guarding": False, "guard": None, "mode": None,
           "queue": [], "todayRounds": [], "todayDiscovered": 0,
           "todayJoined": 0, "todayJoinedIphone": 0, "todayMissed": 0,
           "todaySource": "actions", "pollError": None, "alive": None,
           "statusAgeSecs": None, "runnerEnded": None,
           "stoppedEvidence": None, "todayComplete": False,
           "actionsError": None, "actionsFetchedAt": None,
           "todayDiscoveredIsLowerBound": True}
    spath = os.path.join(root, "state", "status-now.json")
    try:
        with open(spath, "rb") as f:
            status = json.loads(f.read().decode("utf-8", "replace"))
    except FileNotFoundError:
        dev["pollError"] = "没有读到%s的状态记录，当前状态未知" % label
        status = {}
    except Exception:
        dev["pollError"] = "%s的状态记录读不懂，当前状态未知" % label
        status = {}

    ts = status.get("ts")
    ts_dt = parse_iso(ts) if ts else None
    age = int((now - ts_dt).total_seconds()) if ts_dt else None
    dev["hasData"] = bool(status)
    dev["sourceTs"] = ts
    dev["sourceHms"] = ts_dt.strftime("%H:%M:%S") if ts_dt else None
    # fetchedAt 是这次读到的时刻；停更判断只用 sourceTs 现算年龄。
    dev["fetchedAt"] = now.isoformat(timespec="seconds")
    dev["statusAgeSecs"] = age
    dev["alive"] = (-180 <= age <= 180) if age is not None else None
    doing_raw = str(status.get("doing") or "")
    if "runner结束" in doing_raw or "抽奖程序已结束" in doing_raw or "程序结束" in doing_raw:
        dev["runnerEnded"] = True
        dev["stoppedEvidence"] = "状态记录写明抽奖程序已结束"
    if age is None:
        dev["pollError"] = "没有读到%s的记录时间，当前状态未知" % label
    elif age < -180:
        dev["pollError"] = "%s记录时间比现在晚 %d 秒，时钟可能不一致" % (label, -age)
    elif age > 180:
        dev["pollError"] = (
            "%s记录停在 %d 秒前，状态写明抽奖程序已结束；是否拔电没有证据" % (label, age)
            if dev["runnerEnded"] else
            "%s记录已停更 %d 秒，原因未知；不能据此断定停抽或拔电" % (label, age))
    dev["room"] = clean_room(status.get("room"))
    dev["doing"] = clean_doing(status.get("doing"))
    dev["last"] = clean_note(status.get("last"))
    dev["mode"] = status.get("mode")

    guard_raw = status.get("guard")
    guard = None
    if isinstance(guard_raw, dict) and guard_raw.get("room") and guard_raw.get("prize") \
            and isinstance(guard_raw.get("draw_epoch"), (int, float)):
        ms = round(guard_raw["draw_epoch"] * 1000)
        if ms > int(now.timestamp() * 1000):
            guard = {"room": clean_round_room(guard_raw["room"]),
                     "prize": clean_prize(guard_raw["prize"]),
                     "drawAtMs": ms, "drawHms": hms_of_ms(ms)}
    dev["guarding"] = guard is not None
    dev["guard"] = guard

    seen = set()
    queue = []
    for q in status.get("queue") or []:
        if not isinstance(q, dict) or not q.get("room") or not q.get("prize") \
                or not isinstance(q.get("draw"), (int, float)):
            continue
        k = "%s|%s|%s" % (q["room"], q["prize"], q["draw"])
        if k in seen:
            continue
        seen.add(k)
        ms = round(q["draw"] * 1000)
        if ms <= int(now.timestamp() * 1000):
            continue
        if guard is not None and q["room"] == status.get("room"):
            st = "joined_waiting"
        elif status.get("room") and q["room"] == status.get("room"):
            st = "current_room"
        else:
            st = "not_joined"
        queue.append({"room": clean_round_room(q["room"]),
                      "prize": clean_prize(q["prize"]),
                      "drawAtMs": ms, "drawHms": hms_of_ms(ms),
                      "foundAt": q.get("found_at"), "status": st,
                      "sharedFrom": marker_text(q.get("shared_from")),
                      "claimBy": claim_of(q)})
    queue.sort(key=lambda r: r["drawAtMs"])
    if guard:
        dup = any(r["room"] == guard["room"] and r["prize"] == guard["prize"]
                  and r["drawAtMs"] == guard["drawAtMs"] for r in queue)
        if not dup:
            queue.append({"room": guard["room"], "prize": guard["prize"],
                          "drawAtMs": guard["drawAtMs"], "drawHms": guard["drawHms"],
                          "foundAt": None, "status": "joined_waiting",
                          "sharedFrom": None, "claimBy": None})
            queue.sort(key=lambda r: r["drawAtMs"])
    if dev["alive"] is not True or dev["runnerEnded"]:
        # 停更/已结束/时间未知的旧队列与守房不冒充当前轮次。
        dev["queue"] = []
        dev["guard"] = None
        dev["guarding"] = False
    else:
        dev["queue"] = queue

    # 今日记录：读今天的 actions，全部奖品。按文件大小/修改时间缓存解析结果，
    # 页面每 15 秒刷新时不重复读完整天日志；文件变了才重读。
    today = now.strftime("%Y%m%d")
    apath = os.path.join(root, "logs", "actions-%s.jsonl" % today)
    rounds, missed = [], 0
    try:
        st = os.stat(apath)
        cache_key = (apath, st.st_mtime_ns, st.st_size)
        with _ACTIONS_LOCK:
            cached = _ACTIONS_CACHE.get(root)
        if cached and cached[0] == cache_key:
            rounds, missed = cached[1], cached[2]
            dev["todayComplete"] = True
            dev["actionsFetchedAt"] = cached[4]
        else:
            with open(apath, "rb") as f:
                raw = f.read().decode("utf-8", "ignore")
            seen_round, seen_missed = set(), set()
            for line in raw.splitlines():
                try:
                    o = json.loads(line)
                except Exception:
                    continue
                if o.get("action") == "错过":
                    k = (o.get("room"), o.get("prize"),
                         o.get("draw_at") or o.get("ts_start"), o.get("result"))
                    if k in seen_missed:
                        continue
                    seen_missed.add(k)
                    missed += 1
                elif o.get("action") == "轮次汇总" and o.get("draw_at") and o.get("room"):
                    k = (o.get("room"), o.get("prize"), o.get("draw_at"))
                    if k in seen_round:
                        continue
                    seen_round.add(k)
                    d = parse_iso(o["draw_at"])
                    if not d or d.strftime("%Y%m%d") != today:
                        continue
                    rounds.append({"room": clean_round_room(o["room"]),
                                   "prize": clean_prize(o.get("prize") or ""),
                                   "drawHms": d.strftime("%H:%M:%S"),
                                   "resultText": result_text(bare_result(o.get("result")))})
            rounds.sort(key=lambda r: r["drawHms"])
            with _ACTIONS_LOCK:
                _ACTIONS_CACHE[root] = (cache_key, rounds, missed, today, now.isoformat(timespec="seconds"))
            dev["todayComplete"] = True
    except Exception:
        # 读日志失败用同日缓存并标不完整；跨日缓存绝不贴今日标签。
        with _ACTIONS_LOCK:
            cached = _ACTIONS_CACHE.get(root)
        if cached and len(cached) >= 5 and cached[3] == today:
            rounds, missed = cached[1], cached[2]
            dev["actionsFetchedAt"] = cached[4]
            dev["actionsError"] = "今日记录这次没读到，下面是上次读到的"
        elif cached and len(cached) >= 5:
            dev["actionsFetchedAt"] = cached[4]
            dev["actionsError"] = "今日记录还没读到；旧统计是 %s 读到的，不是今天的" % cached[4]
        else:
            dev["actionsError"] = "今日记录这次没读到，今日数不完整"
    stats = status.get("stats") or {}
    dev["todayRounds"] = rounds
    dev["todayJoined"] = len(rounds)
    dev["todayJoinedIphone"] = sum(1 for r in rounds if is_iphone_prize(r["prize"]))
    dev["todayMissed"] = missed
    # stats 是程序重启就清零的会话计数，不能当全天口径；发现数只给下限。
    dev["todayDiscovered"] = len(rounds) + missed
    if dev["todayComplete"] and not dev["actionsFetchedAt"]:
        dev["actionsFetchedAt"] = now.isoformat(timespec="seconds")
    return dev

def board_data():
    now = datetime.datetime.now(TZ)
    devices = [device_board(k, label, root, now) for k, label, root in DEVICES]
    return {"devices": devices, "fromCache": False, "schemaVersion": 2,
            "boardTask": "看板1217",
            "servedAt": now.isoformat(timespec="seconds")}

PAGE = r"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>手机抽奖</title>
<style>
:root{color-scheme:light dark;--bg:#f3f5f8;--surface:#fff;--text:#17212f;--dim:#667085;--faint:#98a2b3;--border:#e6eaf0;--accent:#2563eb;--on-accent:#fff;--track:#e8ecf2;--wait:#1d4ed8;--wait-soft:#eff6ff;--amber:#b45309;--amber-soft:#fffbeb;--good:#027a48;--good-soft:#ecfdf3;--bad:#b42318;--bad-soft:#fef3f2;--gray-soft:#f2f4f7}
@media(prefers-color-scheme:dark){:root{--bg:#0d1219;--surface:#151d28;--text:#e8eef6;--dim:#9aa8bc;--faint:#6e7d92;--border:#243041;--accent:#3b82f6;--track:#1c2635;--wait:#60a5fa;--wait-soft:rgba(59,130,246,.14);--amber:#f5b04c;--amber-soft:rgba(245,176,76,.13);--good:#32d583;--good-soft:rgba(50,213,131,.13);--bad:#f97066;--bad-soft:rgba(249,112,102,.13);--gray-soft:#1c2635}}
*{box-sizing:border-box;margin:0;padding:0}
body{background:var(--bg);color:var(--text);font-family:-apple-system,"PingFang SC","Microsoft YaHei",sans-serif;height:100dvh;overflow:hidden}
#app{max-width:64rem;margin:0 auto;height:100%;display:flex;flex-direction:column;padding:0 12px}
.card{border-radius:12px;border:1px solid var(--border);background:var(--surface);box-shadow:0 1px 3px rgba(16,24,40,.05)}
.seg{display:flex;flex-shrink:0;border-radius:10px;background:var(--track);padding:3px}
.seg button{height:32px;white-space:nowrap;border:0;border-radius:8px;padding:0 10px;font-size:12px;font-weight:600;background:transparent;color:var(--dim);cursor:pointer}
.seg button.on{background:var(--accent);color:var(--on-accent);box-shadow:0 1px 2px rgba(16,24,40,.18)}
.pill{display:inline-block;border-radius:999px;padding:2px 8px;font-size:11.5px;font-weight:600}
.trunc{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.cd{font-weight:700;line-height:1;letter-spacing:-.02em;font-variant-numeric:tabular-nums}
ul{list-style:none}
li+li{border-top:1px solid var(--border)}
</style></head><body>
<div id="app"><p style="padding-top:24px;font-size:14px;color:var(--dim)">正在读记录…</p></div>
<script>
"use strict";
var STALE_MS=3*60*1000;
var state={view:"overview",scope:"iphone",data:null,error:false,refreshing:false,fetchSeq:0,lastFetchOkAt:null,serverOffsetMs:0};
function pad(n){return String(n).padStart(2,"0")}
function countdownText(ms){var s=Math.max(0,Math.floor(ms/1000)),h=Math.floor(s/3600),m=Math.floor(s%3600/60);return h>0?h+":"+pad(m)+":"+pad(s%60):pad(m)+":"+pad(s%60)}
function ageText(ms){var s=Math.max(0,Math.floor(ms/1000));if(s<10)return"不到 10 秒";if(s<60)return s+" 秒";var m=Math.floor(s/60);if(m<60)return m+" 分钟";return Math.floor(m/60)+" 小时 "+(m%60)+" 分钟"}
function esc(s){return String(s==null?"":s).replace(/[&<>"']/g,function(c){return{"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]})}
function isIphone(p){var t=String(p||"").replace(/\s+/g,"").toLowerCase();if(/ipad|手机壳|保护壳|保护套|耳机|手环|macbook/.test(t))return false;return t.indexOf("iphone")>=0||/苹果\d/.test(t)||/苹果(duo|air|pro|max)/.test(t)}
function inScope(p){return state.scope==="all"||isIphone(p)}
function joinedCount(d){return state.scope==="all"?d.todayJoined:d.todayJoinedIphone}
var DOING_PLAIN={"通道断恢复":"恢复连接","查房发现":"查房找福袋","返房":"回直播间","轮次汇总":"记录开奖结果","点图标":"点福袋图标","进房":"进直播间","关弹窗":"关弹窗"};
function doingPhrase(x){var p=DOING_PLAIN[x]||x;return p.indexOf("已结束")>=0?p:"正在"+p}
var NON_ROOM={"通道":1,"汇总":1,"列表页":1,"列表房间":1,"直播列表":1};
function displayRoom(r){return r&&!NON_ROOM[r.trim()]?r:null}
function cleanLast(last){
  var m=last.match(/^(\S+)\s*开奖\d{4}-\d{2}-\d{2}T[\d:]+[^ ]*\s*(?:参加时剩余\d+秒\s*)?结果[:：](.+)$/);
  if(m)return m[1]+" 已开奖，"+m[2].replace(/[（(].*$/,"").trim();
  if(last.indexOf("发表评论")>=0)return"发表评论参加了";
  if(last.indexOf("点头像")>=0)return"点了头像进直播间";
  if(last.indexOf("参加成功")>=0)return"参加成功";
  if(last.length<=16&&/中奖/.test(last))return last.replace(/[(（].*$/,"").trim();
  return null;
}
function hmsOfIso(iso){return iso&&iso.length>=19?iso.slice(11,19):null}
function urgency(ms,base){return ms<=10000?"var(--bad)":ms<=30000?"var(--amber)":base}
function cdHtml(ms,base,size,longSize){
  var t=countdownText(ms),fs=t.length>5?longSize:size;
  return '<p class="cd" style="font-size:'+fs+'px;color:'+urgency(ms,base)+'">'+t+"</p>";
}
function normPrize(p){return p.toLowerCase().replace(/\s+/g,"")}
function normRoom(r){return r.trim().toLowerCase().replace(/[（(].*$/,"").replace(/(?:\.{2,}|…+)\s*$/,"").replace(/\d+\s*月\s*\d*\s*[日号]?\s*$/,"").replace(/\d+\s*$/,"").replace(/[\s·.\-—_]+$/,"").trim()}
function roomsCompat(a,b){var na=normRoom(a),nb=normRoom(b);if(!na||!nb)return false;if(na===nb)return true;var s=na.length<=nb.length?na:nb,l=na.length<=nb.length?nb:na;return s.length>=2&&l.indexOf(s)===0}
function sameRound(a,b){if(normPrize(a.prize)!==normPrize(b.prize))return false;if(!roomsCompat(a.room,b.room))return false;return Math.abs(a.drawAtMs-b.drawAtMs)<=2000}
function resolveMarker(marker,self,devices){
  if(!marker)return[];
  if(marker==="peer")return devices.filter(function(d){return d.key!==self.key}).map(function(d){return d.label});
  var hit=devices.filter(function(d){return d.key===marker||d.label===marker})[0];
  return hit?[hit.label]:[];
}
function sharedDiscovered(devices,now){
  var groups=[];
  devices.forEach(function(d){
    if(freshness(d,now).alert||d.runnerEnded)return;
    d.queue.forEach(function(r){
      if(r.drawAtMs<=now||!inScope(r.prize))return;
      var g=groups.filter(function(g){
        return normPrize(g.prizes[0]||"")===normPrize(r.prize)
          &&g.rooms.some(function(room){return roomsCompat(room,r.room)})
          &&g.draws.some(function(x){return Math.abs(x.drawAtMs-r.drawAtMs)<=2000});
      })[0];
      if(!g){g={rooms:[],prizes:[],draws:[],foundAt:null,discoveredBy:{},claimedBy:{},unjoinedBy:{}};groups.push(g)}
      if(g.rooms.indexOf(r.room)<0)g.rooms.push(r.room);
      g.prizes.push(r.prize);g.draws.push({drawAtMs:r.drawAtMs,drawHms:r.drawHms});
      if(r.foundAt&&(!g.foundAt||r.foundAt<g.foundAt))g.foundAt=r.foundAt;
      var disc=r.sharedFrom?resolveMarker(r.sharedFrom,d,devices):[d.label];
      disc.forEach(function(l){g.discoveredBy[l]=1});
      resolveMarker(r.claimBy,d,devices).forEach(function(l){g.claimedBy[l]=1});
      var ownGuard=d.guard&&sameRound(r,d.guard);
      if(!ownGuard)g.unjoinedBy[d.label]=1;
    });
  });
  var rounds=[];
  groups.forEach(function(g){
    if(!Object.keys(g.unjoinedBy).length)return;
    var score=function(room){return room.length-(/\d$/.test(room)?3:0)};
    var room=g.rooms.slice().sort(function(a,b){return score(b)-score(a)})[0]||"";
    var aliases=g.rooms.filter(function(r){return r!==room&&!roomsCompat(r,room)});
    var counts={};g.prizes.forEach(function(p){counts[p]=(counts[p]||0)+1});
    var prize=Object.keys(counts).sort(function(a,b){return counts[b]-counts[a]||b.length-a.length})[0]||"";
    var first=g.draws.slice().sort(function(a,b){return a.drawAtMs-b.drawAtMs})[0];
    if(!first)return;
    var joinedBy=[],presentBy=[];
    devices.forEach(function(d){
      if(freshness(d,now).alert||d.runnerEnded)return;
      if(d.guard&&d.guard.drawAtMs>now&&sameRound(d.guard,{room:room,prize:prize,drawAtMs:first.drawAtMs}))joinedBy.push(d.label);
      else if(d.room&&g.rooms.some(function(r){return roomsCompat(r,d.room)}))presentBy.push(d.label);
    });
    rounds.push({key:normPrize(prize)+"|"+first.drawAtMs+"|"+normRoom(room),room:room,aliases:aliases,prize:prize,drawAtMs:first.drawAtMs,drawHms:first.drawHms,foundAt:g.foundAt,discoveredBy:Object.keys(g.discoveredBy),claimedBy:Object.keys(g.claimedBy),joinedBy:joinedBy,presentBy:presentBy});
  });
  return rounds.sort(function(a,b){return a.drawAtMs-b.drawAtMs});
}
function freshness(d,now){
  var iso=d.sourceTs,ms=iso?new Date(iso).getTime():null;
  var valid=ms!=null&&isFinite(ms);
  var age=valid?now-ms:null;
  var unknown=!valid||age<-STALE_MS;
  var stale=valid&&age>STALE_MS,stopped=d.alive===false;
  return{ageMs:age,stale:stale,stopped:stopped,unknown:unknown,alert:stale||stopped||unknown||!d.hasData};
}
function staleText(d,now){
  var f=freshness(d,now);
  if(!d.hasData)return d.label+"还没有读到记录，当前状态未知";
  if(f.unknown)return d.label+"记录时间读不懂或明显在未来，当前状态未知";
  var base=d.label+"记录停在 "+(d.sourceHms||"—")+"，已 "+ageText(f.ageMs||0)+"没更新";
  return base+(d.runnerEnded?"；状态写明抽奖程序已结束，是否拔电没有证据":"；原因未知，不能断定停抽或拔电");
}
function livePill(d,now){
  var f=freshness(d,now);
  if(d.runnerEnded||f.stopped||f.stale||f.unknown){
    var t=d.runnerEnded?"程序已结束":f.unknown?"记录时间未知":(f.ageMs!=null?Math.max(0,Math.floor(f.ageMs/60000))+" 分钟没更新":"没在更新");
    return '<span class="pill" style="background:var(--bad-soft);color:var(--bad);flex-shrink:0">'+t+"</span>";
  }
  if(d.alive===true)return '<span style="display:flex;align-items:center;gap:4px;font-size:11.5px;color:var(--dim);flex-shrink:0"><span style="width:6px;height:6px;border-radius:50%;background:var(--good)"></span>正在更新</span>';
  return"";
}
function sharedSection(rounds,now){
  var cap=sharedCap,visible=rounds.length<=cap?rounds.length:Math.max(1,cap-1),hidden=rounds.length-visible;
  var h='<section class="card" style="height:100%;display:flex;flex-direction:column;padding:10px 8px;min-height:0">';
  h+='<div style="display:flex;align-items:center;gap:6px"><h2 class="trunc" style="font-size:14px;font-weight:600">发现未参加</h2>';
  if(rounds.length)h+='<span class="pill" style="background:var(--amber-soft);color:var(--amber);padding:1px 6px">'+rounds.length+"</span>";
  h+="</div>";
  h+='<p class="trunc" style="margin-top:2px;font-size:11.5px;color:var(--faint)">双台共享'+(state.scope==="iphone"?" · 只看 iPhone":"")+"</p>";
  h+='<div id="sharedList" style="margin-top:4px;flex:1;min-height:0">';
  if(rounds.length){
    h+="<ul>";
    rounds.slice(0,visible).forEach(function(r){
      var claimants=r.claimedBy.filter(function(l){return r.joinedBy.indexOf(l)<0});
      var claimText=claimants.length?claimants.join("、")+"认领":(r.joinedBy.length?"等开奖":"未认领");
      var discText=r.discoveredBy.length>1?"双台都发现":r.discoveredBy.length===1?r.discoveredBy[0]+"发现":"发现来源没记录";
      h+='<li style="height:80px;display:flex;flex-direction:column;justify-content:center;overflow:hidden">';
      h+='<p class="trunc" style="font-size:14px;font-weight:600">'+esc(r.room)+"</p>";
      h+='<div style="display:flex;align-items:center;justify-content:space-between;gap:6px">';
      h+=cdHtml(r.drawAtMs-now,r.joinedBy.length?"var(--wait)":"var(--amber)",20,17);
      h+=r.joinedBy.length
        ?'<span class="pill" style="background:var(--good-soft);color:var(--good);padding:1px 6px;font-weight:500;flex-shrink:0">'+esc(r.joinedBy.join("、"))+"已参加</span>"
        :'<span class="pill" style="background:var(--gray-soft);color:var(--dim);padding:1px 6px;font-weight:500;flex-shrink:0">还没参加</span>';
      h+="</div>";
      h+='<p class="trunc" style="font-size:11.5px;color:var(--dim)">'+esc(r.prize)+"·"+r.drawHms.slice(0,5)+"开奖</p>";
      h+='<p class="trunc" style="font-size:11.5px;color:var(--faint)">'+esc(discText)+"·"+esc(claimText)
        +(r.presentBy.length?"·"+esc(r.presentBy.join("、"))+"在房":"")
        +(r.aliases.length?"·也叫「"+esc(r.aliases.join("」「"))+"」":"")+"</p>";
      h+="</li>";
    });
    h+="</ul>";
    if(hidden>0)h+='<p style="height:20px;display:flex;align-items:center;font-size:11.5px;color:var(--faint)">还有 '+hidden+" 条</p>";
  }else{
    h+='<div style="padding-top:8px"><p style="font-size:12px;line-height:1.6;color:var(--dim)">现在没有发现了还没参加的轮次。</p>'
      +'<p style="margin-top:4px;font-size:11.5px;line-height:1.6;color:var(--faint)">发现了会列在这里，不推算下一轮。</p></div>';
  }
  return h+"</div></section>";
}
function deviceCard(d,now,single,sharedCount,nextShared){
  var f=freshness(d,now);
  var guard=d.guard&&d.guard.drawAtMs>now&&inScope(d.guard.prize)?d.guard:null;
  var outGuard=d.guard&&d.guard.drawAtMs>now&&!inScope(d.guard.prize)?d.guard:null;
  var staleMin=f.ageMs!=null?Math.floor(f.ageMs/60000):0;
  var lastText=d.last?cleanLast(d.last):null;
  var h='<section class="card" style="flex:1;min-height:0;display:flex;flex-direction:column;justify-content:space-between;gap:6px;overflow:hidden;padding:8px 10px">';
  h+="<div>";
  h+='<div style="display:flex;align-items:center;justify-content:space-between;gap:8px"><h2 style="font-size:14px;font-weight:700">'+esc(d.label)+"</h2>"+livePill(d,now)+"</div>";
  if(!d.hasData){
    h+='<div style="padding-top:12px"><p style="font-size:14px;font-weight:600;line-height:1.4">还没有读到'+esc(d.label)+'的记录</p>'
      +'<p style="margin-top:4px;font-size:12px;line-height:1.6;color:var(--dim)">'+esc(d.label)+'这边暂时没有数据，点下面的「重新读取」再读一次。</p>';
    if(d.pollError)h+='<p style="margin-top:4px;font-size:12px;font-weight:500;line-height:1.6;color:var(--bad)">读取失败原因：'+esc(d.pollError)+"</p>";
    h+="</div>";
  }else{
    if(f.alert){
      h+='<p role="alert" style="margin-top:6px;border-radius:8px;background:var(--bad-soft);padding:4px 8px;font-size:12px;font-weight:600;line-height:1.4;color:var(--bad)">'
        +esc(staleText(d,now))
        +'<span style="font-weight:400">。下面是最后读到的记录</span></p>';
    }
    h+='<div style="padding-top:'+(single?12:6)+'px">';
    h+=guard
      ?'<span class="pill" style="background:var(--wait-soft);color:var(--wait)">已参加 · 等开奖</span>'
      :'<span class="pill" style="background:var(--gray-soft);color:var(--dim);font-weight:500">没有参加中的轮次</span>';
    h+='<div style="margin-top:4px">';
    h+=guard?cdHtml(guard.drawAtMs-now,"var(--wait)",single?52:42,single?42:34)
      :'<p class="cd" style="font-size:'+(single?52:42)+'px;color:var(--faint)">--:--</p>';
    h+="</div>";
    if(guard){
      h+='<p class="trunc" style="margin-top:6px;font-size:14px;font-weight:600">'+esc(guard.room)+"</p>";
      h+='<p class="trunc" style="margin-top:2px;font-size:12px;color:var(--dim)">'+esc(guard.prize)+" · "+guard.drawHms+" 开奖</p>";
    }else{
      var msg=outGuard?"参加中的是「"+outGuard.room+"」的"+outGuard.prize+"，不在当前显示范围，点「全部奖品」能看到。"
        :sharedCount>0?"双台共享发现了还没参加的 "+sharedCount+" 条，在右边列着。"
        :"参加上了会在这里显示倒计时；发现了还没参加的在右边列着。";
      h+='<p style="margin-top:6px;font-size:12px;line-height:1.6;color:var(--dim)">'+esc(msg)+"</p>";
    }
    h+="</div>";
  }
  h+="</div>";
  if(d.hasData){
    if(single){
      var lastRound=d.todayRounds.filter(function(r){return inScope(r.prize)}).sort(function(a,b){return a.drawHms<b.drawHms?1:-1})[0];
      h+='<div style="border-top:1px solid var(--border);padding-top:8px">';
      if(lastRound){
        h+='<p class="trunc" style="font-size:11.5px;color:var(--faint)">最近参加 · '+lastRound.drawHms.slice(0,5)+" · "+esc(lastRound.resultText)+"</p>";
        h+='<p class="trunc" style="margin-top:2px;font-size:12px;color:var(--dim)">'+esc(lastRound.room)+" "+esc(lastRound.prize)+"</p>";
      }
      if(nextShared){
        h+='<p class="trunc" style="margin-top:8px;font-size:11.5px;color:var(--faint)">发现未参加最近一轮 · <span style="font-weight:600;color:var(--amber)">'+countdownText(nextShared.drawAtMs-now)+"</span> 后开奖</p>";
        h+='<p class="trunc" style="margin-top:2px;font-size:12px;color:var(--dim)">'+esc(nextShared.room)+" "+esc(nextShared.prize)+"</p>";
      }else{
        h+='<p class="trunc" style="margin-top:8px;font-size:12px;color:var(--dim)">现在没有发现了还没参加的轮次</p>';
      }
      h+="</div>";
    }
    h+='<div style="border-top:1px solid var(--border);padding-top:6px">';
    var room=displayRoom(d.room);
    h+='<p style="font-size:12px;line-height:1.6">'
      +(f.alert
        ?(room?'最后记录在<span style="font-weight:600">「'+esc(room)+"」</span>直播间":"最后记录不在任何直播间")
        :(room?'现在在<span style="font-weight:600">「'+esc(room)+"」</span>直播间":"现在不在任何直播间"))
      +(d.doing?"，"+esc(doingPhrase(d.doing)):"")+"</p>";
    if(d.guarding&&!d.guard)h+='<p style="margin-top:2px;font-size:12px;font-weight:500;color:var(--wait)">已参加，留在房间等开奖</p>';
    if(lastText&&!f.alert)h+='<p class="trunc" style="margin-top:2px;font-size:11.5px;color:var(--faint)">刚才：'+esc(lastText)+"</p>";
    if(single&&d.sourceHms)h+='<p style="margin-top:2px;font-size:11.5px;color:var(--faint)">这份记录是 '+d.sourceHms+" 的</p>";
    if(d.pollError&&!f.alert)h+='<p style="margin-top:2px;font-size:11.5px;font-weight:500;color:var(--bad)">最近一次读取没成功：'+esc(d.pollError)+"</p>";
    h+="</div>";
    if(single){
      h+="<div>";
      var dUnknown=d.todayRounds.filter(function(r){return inScope(r.prize)&&r.resultText.indexOf("待查")>=0}).length;
      h+='<p class="trunc" style="font-size:11.5px;line-height:15px;color:var(--faint)">'
        +"今日参加记录 "+joinedCount(d)+(dUnknown?" · 结果待查 "+dUnknown:"")
        +" · 错过 "+d.todayMissed+(state.scope==="iphone"?"（全部奖品）":"")
        +(d.todayComplete?"":" · 今日数不完整")+"</p>";
      if(d.sourceHms)h+='<p class="trunc" style="margin-top:2px;font-size:11.5px;line-height:15px;'+(f.alert?"font-weight:600;color:var(--bad)":"color:var(--faint)")+'">数据 '+d.sourceHms+(f.ageMs!=null?" · 距今"+ageText(f.ageMs):"")+"</p>";
      h+="</div>";
    }else{
      h+='<p class="trunc" style="font-size:11.5px;line-height:15px;'+(f.alert?"font-weight:600;color:var(--bad)":"color:var(--faint)")+'">'
        +(f.alert?"数据 "+(d.sourceHms||"—")+" · "+staleMin+" 分钟没更新"
                 :"今日参加 "+joinedCount(d)+" · 数据 "+(d.sourceHms||"—"))+"</p>";
    }
  }
  return h+"</section>";
}
function todaySection(devices,multi){
  if(state.oldDay)devices=[];
  var rows=[];
  devices.forEach(function(d){d.todayRounds.filter(function(r){return inScope(r.prize)}).forEach(function(r){rows.push({drawHms:r.drawHms,room:r.room,prize:r.prize,resultText:r.resultText,deviceLabel:d.label})})});
  rows.sort(function(a,b){return a.drawHms<b.drawHms?1:a.drawHms>b.drawHms?-1:0});
  var cap=todayCap,visible=Math.min(rows.length,cap),hidden=rows.length-visible;
  var joined=devices.reduce(function(s,d){return s+joinedCount(d)},0);
  var missed=devices.reduce(function(s,d){return s+d.todayMissed},0);
  var unknown=rows.filter(function(r){return r.resultText.indexOf("待查")>=0}).length;
  var h='<section class="card" style="flex-shrink:0;display:flex;flex-direction:column;padding:8px 10px;height:clamp(118px,21dvh,180px)">';
  h+='<div style="display:flex;height:24px;align-items:baseline;justify-content:space-between;gap:8px"><h2 style="flex-shrink:0;font-size:14px;font-weight:600">'+(state.oldDay?'昨日旧记录':'今日记录')+'</h2>'
    +'<p class="trunc" style="font-size:11.5px;color:var(--faint)">'
    +"参加记录 "+joined+(multi?"台次":"")+(unknown?" · 结果待查 "+unknown:"")
    +" · 错过 "+missed+(state.scope==="iphone"?"（全部奖品，未分奖品）":"")
    +(hidden>0?" · 另有 "+hidden+" 条":"")+(devices.some(function(d){return !d.todayComplete})?" · 今日数不完整":"")+"</p></div>";
  h+='<div id="todayList" style="flex:1;min-height:0">';
  if(rows.length){
    h+="<ul>";
    rows.slice(0,visible).forEach(function(r){
      h+='<li style="display:flex;height:24px;align-items:center;gap:8px;font-size:12px">';
      h+='<span style="width:38px;flex-shrink:0;font-variant-numeric:tabular-nums;color:var(--faint)">'+r.drawHms.slice(0,5)+"</span>";
      if(multi)h+='<span style="width:28px;flex-shrink:0;color:var(--dim)">'+esc(r.deviceLabel)+"</span>";
      h+='<span class="trunc" style="flex:1;min-width:0;font-weight:500">'+esc(r.room)+"</span>";
      h+='<span class="trunc" style="max-width:76px;flex-shrink:0;color:var(--dim)">'+esc(r.prize)+"</span>";
      h+=r.resultText==="中奖了"
        ?'<span class="pill" style="background:var(--good-soft);color:var(--good);padding:1px 6px;flex-shrink:0">中奖了</span>'
        :'<span style="flex-shrink:0;font-weight:500;color:'+(r.resultText.indexOf("等")>=0?"var(--wait)":"var(--dim)")+'">'+esc(r.resultText)+"</span>";
      h+="</li>";
    });
    h+="</ul>";
  }else{
    h+='<p style="padding-top:4px;font-size:12px;color:var(--dim)">'+(state.scope==="iphone"?"今天还没有参加过 iPhone 福袋。":"今天还没有参加过福袋。")+"</p>";
  }
  return h+"</div></section>";
}
var sharedCap=4,todayCap=4;
function segHtml(options,value,fn){
  var h='<div class="seg" role="tablist">';
  options.forEach(function(o){
    h+='<button type="button" role="tab" class="'+(value===o.value?"on":"")+'" onclick="'+fn+"('"+o.value+"')\">"+esc(o.label)+"</button>";
  });
  return h+"</div>";
}
window.setView=function(v){state.view=v;render()};
window.setScope=function(v){state.scope=v;render()};
window.refreshNow=function(){fetchBoard()};
function render(){
  var app=document.getElementById("app"),now=Date.now()+state.serverOffsetMs;
  var data=state.data;
  if(state.error&&!data){app.innerHTML='<p style="padding-top:24px;font-size:14px;font-weight:500;color:var(--bad)">看板数据没读出来，稍后再试。</p>';return}
  if(!data)return;
  var devices=data.devices||[],multi=devices.length>1;
  var selected=devices.filter(function(d){return d.key===state.view})[0]||null;
  var activeView=!multi?(devices[0]?devices[0].key:"overview"):selected?state.view:"overview";
  var activeDevice=activeView==="overview"?null:(devices.filter(function(d){return d.key===activeView})[0]||devices[0]||null);
  var shared=sharedDiscovered(devices,now);
  var todayDevices=activeDevice?[activeDevice]:devices;
  var h="";
  if(devices.every(function(d){return !d.hasData})){
    h+='<section style="padding-top:24px;flex:1"><p style="font-size:14px;font-weight:600">还没有读到记录</p>'
      +'<p style="margin-top:4px;font-size:12px;color:var(--dim)">点下面的「重新读取」读一次 Windows 上的福袋记录。</p>';
    devices.forEach(function(d){if(d.pollError)h+='<p style="margin-top:4px;font-size:12px;font-weight:500;color:var(--bad)">'+esc(d.label)+"读取失败原因："+esc(d.pollError)+"</p>"});
    h+="</section>";
  }else{
    h+='<div style="display:flex;align-items:center;gap:8px;padding-top:10px">';
    if(multi)h+=segHtml([{value:"overview",label:"总览"}].concat(devices.map(function(d){return{value:d.key,label:d.label}})),activeView,"setView");
    h+=segHtml([{value:"iphone",label:"只看iPhone"},{value:"all",label:"全部奖品"}],state.scope,"setScope");
    h+="</div>";
    var alerts=devices.filter(function(d){return freshness(d,now).alert});
    var servedDay=data.servedAt?new Date(data.servedAt).toDateString():null;
    state.oldDay=!!(servedDay&&servedDay!==new Date(now).toDateString());
    if(state.error||alerts.length||state.oldDay){
      h+='<p role="alert" style="margin-top:8px;border-radius:8px;background:var(--bad-soft);padding:6px 8px;font-size:12px;font-weight:600;line-height:1.5;color:var(--bad)">';
      if(state.oldDay)h+="已经换日，下面是昨天的旧记录，不是今天的。";
      if(state.error)h+="页面没读到新数据"+(state.lastFetchOkAt?"，上次成功是 "+new Date(state.lastFetchOkAt).toLocaleTimeString("zh-CN",{timeZone:"Asia/Shanghai",hour12:false}):"")+"，下面是旧记录。";
      h+=alerts.map(function(d){return esc(staleText(d,now))}).join("；");
      h+="</p>";
    }
    h+='<div style="flex:1;min-height:0;padding:8px 0"><div style="display:flex;height:100%;min-height:0;flex-direction:column;gap:8px">';
    h+='<div style="display:grid;flex:1;min-height:0;grid-template-columns:57fr 43fr;gap:8px">';
    h+='<div style="display:flex;min-height:0;min-width:0;flex-direction:column;gap:8px">';
    if(activeView==="overview")devices.forEach(function(d){h+=deviceCard(d,now,false,shared.length,null)});
    else if(activeDevice)h+=deviceCard(activeDevice,now,true,shared.length,shared[0]||null);
    h+="</div>";
    h+='<div style="min-height:0;min-width:0">'+sharedSection(shared,now)+"</div>";
    h+="</div>";
    h+=todaySection(todayDevices,multi);
    h+="</div></div>";
  }
  h+='<footer style="border-top:1px solid var(--border);padding:8px 0"><div style="display:flex;align-items:center;gap:12px">'
    +'<button type="button" onclick="refreshNow()" style="height:32px;flex-shrink:0;border:0;border-radius:999px;background:var(--accent);padding:0 16px;font-size:12px;font-weight:600;color:var(--on-accent);cursor:pointer">'
    +(state.refreshing?"正在读…":"重新读取")+"</button>"
    +(state.error
      ?'<p class="trunc" style="font-size:11.5px;font-weight:500;color:var(--bad)">刚才没读到新记录，显示的是上次读到的。</p>'
      :'<p style="font-size:11.5px;color:var(--faint)">页面每 15 秒自动更新一次 · 家里电脑直读</p>')
    +"</div></footer>";
  app.innerHTML=h;
  var sl=document.getElementById("sharedList"),tl=document.getElementById("todayList");
  var changed=false;
  if(sl){var c=Math.max(1,Math.floor(sl.clientHeight/80));if(c!==sharedCap){sharedCap=c;changed=true}}
  if(tl){var c2=Math.min(6,Math.max(3,Math.floor(tl.clientHeight/24)));if(c2!==todayCap){todayCap=c2;changed=true}}
  if(changed)render();
}
function fetchBoard(){
  if(state.refreshing)return;
  state.refreshing=true;
  var seq=++state.fetchSeq;
  var ctrl=("AbortController" in window)?new AbortController():null;
  var timer=ctrl?setTimeout(function(){ctrl.abort()},8000):null;
  fetch("/api/board",{cache:"no-store",signal:ctrl?ctrl.signal:undefined}).then(function(r){
    if(!r.ok)throw new Error(r.status);
    return r.json();
  }).then(function(d){
    if(seq!==state.fetchSeq)return;
    if(d.servedAt)state.serverOffsetMs=new Date(d.servedAt).getTime()-Date.now();
    state.data=d;state.error=false;state.refreshing=false;state.lastFetchOkAt=Date.now();render();
  }).catch(function(){
    if(seq!==state.fetchSeq)return;
    state.error=true;state.refreshing=false;render();
  }).then(function(){if(timer)clearTimeout(timer)});
}
fetchBoard();
setInterval(fetchBoard,15000);
setInterval(render,1000);
window.addEventListener("online",fetchBoard);
document.addEventListener("visibilitychange",function(){if(!document.hidden)fetchBoard()});
</script></body></html>
"""

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path.startswith("/api/board"):
            try:
                body = json.dumps(board_data(), ensure_ascii=False).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except Exception as e:
                log("api error: %r" % (e,))
                self.send_error(500)
        elif self.path.startswith("/healthz"):
            body = ("ok " + datetime.datetime.now(TZ).isoformat(timespec="seconds")).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif self.path == "/" or self.path.startswith("/?"):
            body = PAGE.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_error(404)

    def log_message(self, fmt, *args):
        pass

if __name__ == "__main__":
    log("board server starting on port %d (pid %d)" % (PORT, os.getpid()))
    # 绑全部网卡，靠 Windows 防火墙只放行 Tailscale 网段 100.64.0.0/10
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
