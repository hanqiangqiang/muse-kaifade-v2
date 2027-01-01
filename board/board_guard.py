#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""看板发布前自查候选（2026-12-20 Gemini 三件之三，未部署）。

背景：2026-12-20 凌晨云端看板 today* 数字与快照定性不一致
（跨午夜轮次被丢弃、覆盖前待查轮残留），02:12 已修口径；
本件是防复发检查，部署在 Windows board_preprocess.py 写
board-data.json 之前：校验不过就不发布新数据（保留上一份，
其 generated_at 自然变旧、前端停更红字），并写告警记录。

检查项（全部只读校验，不改数据）：
1. 每台 score 与 merged_rounds 重算一致
   （joined/confirmed/unknown/won/lost/pending/by_prize 合计）。
2. 查通知定性覆盖已生效：exclude 的轮次不得还在 merged_rounds 里；
   lost 的轮次必须 result 含未中且 confirmed=True。
3. 截图归属：shot 只许 confirmed=True 的轮次有；同一 shot id
   不得贴到两轮；shot 时间须在开奖前 300 秒至开奖后 30 秒内
   （与 attach 的匹配窗口一致）；unconfirmed_shot 只许
   confirmed=False 的轮次有（现行展示规则未确认不放成功图）。
4. 停更标注前提：generated_at 必须可解析且不早于各台 status.ts
   减容差；status.ts 距 generated_at 超过 stale_s 时必须在
   device 上带 stale 标记（或由前端按 generated_at/status.ts
   差值红字——校验只保证两个时间戳都存在可解析，差值可算）。
   iPhone/小米整天没跑（score=None 或今日 0 轮且 status 为昨日）
   不算错误，跳过数字校验但仍校验时间戳可解析（有 status 时）。

返回 (errors, warnings)：errors 非空=不发布；warnings 只记录。
"""
import datetime

TZ = datetime.timezone(datetime.timedelta(hours=8))
SHOT_BEFORE, SHOT_AFTER = 300, 30


def _parse(v):
    try:
        dt = datetime.datetime.fromisoformat(str(v))
    except Exception:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=TZ)


def _recompute(merged, batch7=False):
    # batch7: 参加不含人工排除轮, 确认只认程序确认, 未知奖品单列计入
    score = {"joined": 0, "confirmed": 0, "unknown": 0,
             "won": 0, "lost": 0, "pending": 0, "by_prize": {}}
    # pending 同源口径(2026-12-30, 与 board_preprocess._score_b7 一致):
    # 状态不明守房轮(守房但没确认参加、人工未定性)计 unknown+pending,
    # 不标 lost/won; 人工 lost/won 已定性不算 pending; exclude 不算。
    score["_pending_base"] = 0
    for r in merged:
        if batch7 and (r.get("excluded")
                       or r.get("manual_label") in ("exclude", "excluded")):
            continue
        p = r.get("prize_display") or r.get("prize") or ""
        score["by_prize"][p] = score["by_prize"].get(p, 0) + 1
        res = str(r.get("result") or "")
        if batch7:
            if r.get("joined"):
                score["joined"] += 1
                score["_pending_base"] += 1
            if r.get("confirmed") is True:
                score["confirmed"] += 1
            manual = r.get("manual_label")
            if r.get("confirmed") is not True \
                    and manual not in ("lost", "won") \
                    and (r.get("joined") or r.get("guard")):
                score["unknown"] += 1
                score["pending"] += 1
                if not r.get("joined"):
                    score["_pending_base"] += 1
            elif manual in ("lost", "won"):
                score["lost" if manual == "lost" else "won"] += 1
                if not r.get("joined"):
                    score["_pending_base"] += 1
            elif r.get("joined"):
                if "中奖" in res and "未中" not in res and "没中" not in res and "需核实" not in res:
                    score["won"] += 1
                elif "未中" in res or "没中" in res:
                    score["lost"] += 1
                else:
                    score["pending"] += 1
            continue
        score["joined"] += 1
        score["_pending_base"] += 1
        if r.get("confirmed") is True:
            score["confirmed"] += 1
        else:
            score["unknown"] += 1
        if "中奖" in res and "未中" not in res and "没中" not in res and "需核实" not in res:
            score["won"] += 1
        elif "未中" in res or "没中" in res:
            score["lost"] += 1
        else:
            score["pending"] += 1
    return score


def validate_board(data, overrides=None, stale_s=180, batch7=None):
    errors, warnings = [], []
    if not isinstance(data, dict):
        return ["board data 不是 dict"], warnings
    gen = _parse(data.get("generated_at"))
    if gen is None:
        errors.append("generated_at 缺失或不可解析，停更无从标注")
    devices = data.get("devices")
    if not isinstance(devices, dict) or not devices:
        return errors + ["devices 缺失"], warnings
    overrides = overrides if isinstance(overrides, list) else []
    if batch7 is None:
        batch7 = bool(data.get("batch7_enabled"))
    for key, dev in devices.items():
        if not isinstance(dev, dict):
            errors.append(f"{key}: device 不是 dict")
            continue
        status = dev.get("status") or {}
        sts = _parse(status.get("ts")) if status else None
        if status and sts is None:
            errors.append(f"{key}: status.ts 不可解析，停更无从标注")
        if gen and sts and (gen - sts).total_seconds() > stale_s \
                and not dev.get("stale"):
            warnings.append(
                f"{key}: status 已停更 {int((gen - sts).total_seconds())} 秒，"
                "前端须红字标注（device 未带 stale 标记）")
        merged = dev.get("merged_rounds")
        score = dev.get("score")
        if merged is None:
            merged = []
        if score is None:
            if merged:
                errors.append(f"{key}: 有 {len(merged)} 轮但 score=None")
            continue
        # 1. score 重算
        want = _recompute(merged, batch7=batch7)
        for f in ("joined", "confirmed", "unknown", "won", "lost", "pending"):
            if score.get(f) != want[f]:
                errors.append(
                    f"{key}: score.{f}={score.get(f)} 与 merged_rounds "
                    f"重算 {want[f]} 不一致")
        bp = score.get("by_prize") or {}
        if not batch7 and sum(bp.values()) != want["joined"]:
            errors.append(
                f"{key}: by_prize 合计 {sum(bp.values())} != joined {want['joined']}")
        # pending 含状态不明守房轮(不在 joined 内), 基数用重算的
        # _pending_base=joined+状态不明守房轮, 不再硬等 joined。
        if score.get("won", 0) + score.get("lost", 0) \
                + score.get("pending", 0) != want.get("_pending_base", want["joined"]):
            errors.append(f"{key}: won+lost+pending != joined+状态不明守房")
        _need = [r for r in merged if "需核实" in str(r.get("result") or "")]
        if _need and (score.get("won") or 0) > want["won"]:
            errors.append(
                f"{key}: 含需核实轮次 {len(_need)} 条不得计 won "
                f"(score.won={score.get('won')} 真中奖重算={want['won']})")
        # 2. 定性覆盖生效
        for o in overrides:
            if o.get("device") != key:
                continue
            for r in merged:
                if str(o.get("draw_minute") or "") != str(r.get("draw_at") or "")[:16]:
                    continue
                if str(o.get("room_contains") or "") not in str(r.get("room") or ""):
                    continue
                if o.get("action") == "exclude":
                    if batch7:
                        # batch7: exclude 单列保留, 须标 excluded 且不计参加
                        if not r.get("excluded") or \
                                r.get("manual_label") != "exclude":
                            errors.append(
                                f"{key}: 定性 exclude 未单列标注 "
                                f"{r.get('room')} {r.get('draw_at')}")
                    else:
                        errors.append(
                            f"{key}: 定性 exclude 的轮次仍在看板 "
                            f"{r.get('room')} {r.get('draw_at')}")
                elif o.get("action") == "lost":
                    if batch7:
                        # batch7: 人工 lost 只写 manual_label, 不改程序确认
                        if r.get("manual_label") != "lost":
                            errors.append(
                                f"{key}: 定性 lost 未生效 {r.get('room')} "
                                f"{r.get('draw_at')} "
                                f"manual_label={r.get('manual_label')}")
                    elif "未中" not in str(r.get("result") or "") \
                            or r.get("confirmed") is not True:
                        errors.append(
                            f"{key}: 定性 lost 未生效 {r.get('room')} "
                            f"{r.get('draw_at')} result={r.get('result')} "
                            f"confirmed={r.get('confirmed')}")
        # 3. 截图归属
        seen_shots = {}
        for r in merged:
            draw = _parse(r.get("draw_at"))
            shot = r.get("shot")
            if shot:
                if r.get("confirmed") is not True:
                    errors.append(
                        f"{key}: 未确认轮贴了成功截图 {r.get('room')} "
                        f"{r.get('draw_at')} confirmed={r.get('confirmed')}")
                sid = shot.get("id")
                if sid in seen_shots:
                    errors.append(f"{key}: 截图 {sid} 贴到两轮")
                seen_shots[sid] = r
                sts2 = _parse(shot.get("ts"))
                if draw and sts2:
                    delta = (draw - sts2).total_seconds()
                    if not (-SHOT_AFTER <= delta <= SHOT_BEFORE):
                        errors.append(
                            f"{key}: 截图时间不在开奖窗口内 {r.get('room')} "
                            f"draw={r.get('draw_at')} shot_ts={shot.get('ts')}")
                elif shot:
                    errors.append(f"{key}: 截图 ts 不可解析 {r.get('room')}")
            ushot = r.get("unconfirmed_shot")
            if ushot and (r.get("confirmed") is True if batch7
                          else r.get("confirmed") is not False):
                errors.append(
                    f"{key}: 已确认/不明轮带 unconfirmed_shot "
                    f"{r.get('room')} {r.get('draw_at')}")
    return errors, warnings
