# -*- coding: utf-8 -*-
"""Batch1 shadow page classification (runner side). Spec 1.2 + Codex #3.

Shadow mode only classifies and records; it never changes the formal
action path:

- No extra OCR, no extra screenshot: classify() is a pure function of
  the OCR result the formal path already obtained.
- No business-state mutation: the input is deep-copied in the safe
  wrapper and classify() itself only reads.
- Any exception inside shadow code is contained by shadow_observe();
  the formal flow continues exactly as before. Acceptance: the formal
  operation sequence is identical with shadow on / off / raising /
  log-write failing (see tests/test_batch1.py).

Fixed precedence (foreground popup beats background list):
  empty frame
  -> application-unresponsive popup
  -> coupon popup
  -> multi-popup (primary kind still chosen by the fixed order)
  -> lock screen -> login page -> payment page -> other popup
  -> already in live room -> still on live list -> truly unreadable
     (loading frames land in unreadable, never in entered)

It reuses the runner's existing popup_kind / POPUPS table /
_entry_frame_state via injected callables, and fills the known gap that
_entry_frame_state does not check popups -- in the shadow layer only;
the formal path is untouched.
"""
import copy
import time

CAT_EMPTY = "empty_frame"
CAT_UNRESPONSIVE = "popup_unresponsive"
CAT_COUPON = "popup_coupon"
CAT_MULTI = "multi_popup"
CAT_LOCK = "lock_screen"
CAT_LOGIN = "login_page"
CAT_PAYMENT = "payment_page"
CAT_OTHER_POPUP = "other_popup"
CAT_WRONG_PAGE = "wrong_page"
CAT_IDENTITY_MISMATCH = "identity_mismatch"
CAT_NETWORK = "network_error"
CAT_VERIFY_FAILED = "verify_failed"
CAT_ENTERED = "entered_live_room"
CAT_LIST = "still_on_list"
CAT_UNREADABLE = "unreadable"
CAT_LOADING = "loading_unreadable"
CAT_BLUR = "blur_loading"

# popup kind names as used by runner POPUPS / popup_kind
KIND_UNRESPONSIVE = "应用无响应"
KIND_COUPON = "优惠券"
KIND_PAYMENT = "支付/团购"
KIND_WISDOM = "智慧助手位置"

LOADING_KEYS = ("加载中", "正在加载", "网络异常", "点击重试")
# Home/profile/drawer markers: the formal _entry_frame_state only checks
# these after page_stable, so a home feed (关注/粉丝 on screen) can be
# judged "entered"; the shadow layer checks them before entered.
WRONG_PAGE_KEYS = ("编辑主页", "编辑资料", "我的关注", "通知消息",
                   "超级福袋助手")


def is_blur_loading_frame(d):
    """整屏模糊加载页 (CALIBERS 1.4 定死): 状态栏行在、正文区零可读行。
    正文行 = y>60 且文本不是单独 X/x/×; 阈值 0 不放宽 (宁漏不错);
    空帧 (无任何行) 是识图失败/息屏, 不是模糊页; 右上角 X 不作必需;
    置信度均值无区分度禁用; 加载中文本词既非必要也非充分, 不用。"""
    lines = (d or {}).get("lines") or []
    if not lines:
        return False
    status = [l for l in lines if isinstance(l, dict)
              and l.get("y", 0) <= 60]
    content = [l for l in lines if isinstance(l, dict)
               and l.get("y", 0) > 60
               and str(l.get("text", "")).strip() not in ("X", "x", "×")]
    return bool(status) and not content


def all_popup_kinds(txt, popups):
    """Every popup kind present in the text (runner popup_kind returns
    only the first). Same matching rules as runner.popup_kind, including
    the relaxed unresponsive rule from 2026-12-26."""
    kinds = []
    if "关闭应用" in txt and ("无响应" in txt or "等待" in txt):
        kinds.append(KIND_UNRESPONSIVE)
    if "智慧助手" in txt and "访问位置信息" in txt:
        kinds.append(KIND_WISDOM)
    for entry in popups or ():
        kind, keys = entry[0], entry[1]
        if kind in (KIND_WISDOM, KIND_UNRESPONSIVE):
            # exact-sentence unresponsive keys still count as present
            if kind == KIND_UNRESPONSIVE and KIND_UNRESPONSIVE not in kinds \
                    and any(k in txt for k in keys):
                kinds.append(kind)
            continue
        if any(k in txt for k in keys):
            kinds.append(kind)
    return kinds


def _primary_popup(kinds):
    """Fixed order: unresponsive -> coupon -> payment -> rest (table
    order preserved for the rest)."""
    for want in (KIND_UNRESPONSIVE, KIND_COUPON, KIND_PAYMENT):
        if want in kinds:
            return want
    return kinds[0] if kinds else None


def classify(d, room=None, *, popup_kind=None, popups=(),
             entry_frame_state=None, is_live_list=None,
             is_lock_screen=None, is_login_page=None,
             host_state=None):
    """Pure classification of one OCR result dict. Read-only.

    Returns dict: category, popup_kinds, primary_popup, entry_state
    (what the formal _entry_frame_state said, for comparison), reason.
    """
    lines = []
    if isinstance(d, dict):
        lines = d.get("lines") or []
    if not lines:
        return {"category": CAT_EMPTY, "popup_kinds": [],
                "primary_popup": None, "entry_state": "unknown",
                "reason": "no_ocr_lines"}
    txt = " ".join(str(l.get("text", "")) for l in lines
                   if isinstance(l, dict))
    kinds = all_popup_kinds(txt, popups)
    # cross-check with the formal popup_kind so shadow never disagrees
    # about the primary kind the formal path would act on
    formal_kind = popup_kind(txt) if popup_kind else None
    if formal_kind and formal_kind not in kinds:
        kinds.append(formal_kind)
    entry_state = None
    if entry_frame_state is not None:
        entry_state = entry_frame_state(room, d)

    def out(category, reason, subcategory=None):
        return {"category": category, "subcategory": subcategory or category,
                "popup_kinds": kinds,
                "primary_popup": _primary_popup(kinds),
                "formal_popup_kind": formal_kind,
                "entry_state": entry_state, "reason": reason}

    # foreground popups first, fixed order; multi-popup is its own
    # category but the primary kind follows the same fixed order
    if len(kinds) >= 2:
        return out(CAT_MULTI, "multiple_popups:%s" % ",".join(kinds))
    if KIND_UNRESPONSIVE in kinds:
        return out(CAT_UNRESPONSIVE, "unresponsive_popup_foreground")
    if KIND_COUPON in kinds:
        return out(CAT_COUPON, "coupon_popup_foreground")
    if is_lock_screen is not None and is_lock_screen(d):
        return out(CAT_LOCK, "lock_screen")
    if is_login_page is not None and is_login_page(d):
        return out(CAT_LOGIN, "login_page")
    if KIND_PAYMENT in kinds:
        return out(CAT_PAYMENT, "payment_page")
    if kinds:
        return out(CAT_OTHER_POPUP, "popup:%s" % kinds[0])
    if any(k in txt for k in WRONG_PAGE_KEYS) or (
            "首页" in txt and "朋友" in txt and "消息" in txt):
        return out(CAT_WRONG_PAGE, "home_or_profile_page",
                   subcategory="wrong_page")
    # Explicit identity mismatch is readable, never true-unreadable.
    _host = None
    if host_state is not None:
        try:
            _host = host_state(room, d)
        except Exception:
            _host = None
    if _host == "other" or entry_state == "wrong_identity":
        return out(CAT_IDENTITY_MISMATCH, "host_identity_mismatch_readable",
                   subcategory="identity_mismatch")
    if entry_state == "wrong":
        return out(CAT_WRONG_PAGE, "entry_state_wrong_readable_page",
                   subcategory="wrong_page")
    # no popup: reuse the formal entry-state judgement
    if entry_state == "entered":
        return out(CAT_ENTERED, "entry_state_entered")
    if entry_state == "list" or (is_live_list is not None
                                 and is_live_list(d)):
        return out(CAT_LIST, "entry_state_list")
    # blur is a subclass of truly-unreadable: only after every positive
    # identification (popups/lock/login/wrong/entered/list) has missed,
    # before generic unreadable.  entry_state blur/loading passes through.
    if entry_state == "blur" or is_blur_loading_frame(d):
        return out(CAT_BLUR, "blur_loading_frame")
    if entry_state == "loading":
        return out(CAT_LOADING, "loading_frame_not_entered")
    if any(k in txt for k in ("网络异常", "点击重试", "网络连接失败")):
        return out(CAT_NETWORK, "network_error_not_unreadable",
                   subcategory="network_error")
    if any(k in txt for k in LOADING_KEYS):
        return out(CAT_LOADING, "loading_frame_not_entered")
    return out(CAT_UNREADABLE, "entry_state_%s" % (entry_state or "none"))


def shadow_observe(d, room=None, *, enabled=True, classify_fn=None,
                   record_fn=None, expected=None, frame=None,
                   request_id=None, device=None, account=None,
                   round_id=None, action=None, **classify_kwargs):
    """Safe wrapper used by the runner. Returns the classification dict
    or None (disabled / shadow failure). Never raises, never mutates
    the caller's OCR dict, never calls OCR/screenshot, and a failing
    record_fn (log write) is contained too."""
    if not enabled:
        return None
    try:
        snapshot = copy.deepcopy(d)
        fn = classify_fn or classify
        result = fn(snapshot, room, **classify_kwargs)
        rec = {
            "ts": time.time(),
            "room": room,
            "expected": expected,
            "shadow_category": result.get("category"),
            "popup_kinds": result.get("popup_kinds"),
            "primary_popup": result.get("primary_popup"),
            "entry_state": result.get("entry_state"),
            "reason": result.get("reason"),
            "request_id": request_id, "device": device,
            "account": account, "round_id": round_id, "action": action,
            "subcategory": result.get("subcategory"),
            "frame_id": (frame or {}).get("frame_id"),
            "frame_path": (frame or {}).get("frame_path"),
            "frame_save_state": (frame or {}).get("frame_save_state"),
        }
        if record_fn is not None:
            try:
                record_fn(rec)
            except Exception:
                pass  # log failure must not affect the formal flow
        return rec
    except Exception:
        return None  # shadow failure must not affect the formal flow
