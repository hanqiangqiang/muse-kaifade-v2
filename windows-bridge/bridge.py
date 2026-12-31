#!/usr/bin/env python3
"""Windows local bridge v2.1: adb screenshot + RapidOCR (reliability fixes).

Same interface / coordinate system (720x1560) / X-Token auth as v2.
Changes vs v2:
  - all adb operations serialized with a device lock (try/finally)
  - tighter, configurable timeouts: probe 5s, tap/swipe/key 8s,
    screenshot 15s, shell 15s (env BRIDGE_TIMEOUT_*)
  - tap/swipe/key/shell check returncode; failure is reported, never
    faked as success; adb timeout returns 504 quickly
  - region/scale/coordinate/required-field validation -> HTTP 400
  - OCR model warmed up at startup (no ~22s first-request stall)
  - JSONL structured log: time, endpoint, ms, status, error (no token,
    no shell command text)
  - daemon_threads on the HTTP server

Endpoints (header X-Token required):
  GET  /health          -> {"ok": true, "device": "..."}
  GET  /ocr[?region=x,y,w,h&scale=1] -> {"shot_ms","ocr_ms","lines":[...]}
  GET  /shot            -> PNG screenshot
  POST /tap   {"x":..,"y":..}
  POST /swipe {"x1":..,"y1":..,"x2":..,"y2":..,"ms":300}
  POST /key   {"code":4}
  POST /shell {"cmd":"..."}

Config via environment: BRIDGE_TOKEN (required), BRIDGE_PORT (8765),
ADB_SERIAL (192.168.31.219:5555), BRIDGE_BIND (127.0.0.1),
BRIDGE_LOG (bridge.jsonl next to this file),
BRIDGE_TIMEOUT_PROBE/_ACTION/_SHOT/_SHELL (seconds).
Batch1 step frames: STEPFRAME_ENABLED (default off), STEPFRAME_DIR,
STEPFRAME_MAX_QUEUE_ITEMS/_MAX_FRAME_BYTES/_MAX_QUEUE_BYTES,
STEPFRAME_CAP_BYTES (default 15GB), STEPFRAME_MAX_AGE_DAYS (default 14),
STEPFRAME_JPEG_QUALITY (default 75), STEPFRAME_LOG. When enabled, /ocr
responses add request_id/frame_id/frame_path/frame_captured_at/
frame_save_state/frame_kind/frame_region; when disabled the response
is unchanged from pre-batch1.
"""
import io
import re
import json
import os
import subprocess
import threading
import time
from datetime import datetime, timezone
from urllib.parse import urlparse, parse_qs
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TOKEN = os.environ.get("BRIDGE_TOKEN", "")
PORT = int(os.environ.get("BRIDGE_PORT", "8765"))
BIND = os.environ.get("BRIDGE_BIND", "127.0.0.1")
SERIAL = os.environ.get("ADB_SERIAL", "192.168.31.219:5555")
LOG_PATH = os.environ.get(
    "BRIDGE_LOG",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "bridge.jsonl"),
)

# --- batch1 step frames (spec 1.1): async JPG evidence per /ocr frame.
# Disabled by default (STEPFRAME_ENABLED=1 enables, per device); when
# disabled or stepframe.py is absent the bridge behaves exactly as
# before batch1. The saver thread never holds the device/OCR locks.
BRIDGE_DEVICE = "huawei"
_PROCESS_STARTED_AT = time.time()
try:
    import sys as _sys
    for _p in (os.path.dirname(os.path.abspath(__file__)),
               os.path.dirname(os.path.dirname(os.path.abspath(__file__)))):
        if _p not in _sys.path:
            _sys.path.insert(0, _p)
    import stepframe as _stepframe
    STEPFRAMES = _stepframe.StepFrameStore.from_env(
        os.path.join(os.path.dirname(os.path.abspath(__file__)),
                     "stepframes"))
    if STEPFRAMES.enabled and STEPFRAMES.device not in (None, BRIDGE_DEVICE):
        raise ValueError("stepframe device mismatch")
    if STEPFRAMES is not None and not STEPFRAMES.device:
        STEPFRAMES.device = BRIDGE_DEVICE
except Exception as _sf_exc:  # missing module must not break the bridge
    if os.environ.get("STEPFRAME_ENABLED","").strip().lower() in ("1","yes","true","on"):
        raise RuntimeError("enabled stepframe unavailable") from _sf_exc
    _stepframe = None
    STEPFRAMES = None
    print("stepframe disabled (import/init failed):", _sf_exc)

SCREEN_W, SCREEN_H = 720, 1600


def _timeout(name, default):
    try:
        v = float(os.environ.get(name, default))
        return v if 0 < v <= 60 else float(default)
    except (TypeError, ValueError):
        return float(default)


TIMEOUT_PROBE = _timeout("BRIDGE_TIMEOUT_PROBE", 5)
TIMEOUT_ACTION = _timeout("BRIDGE_TIMEOUT_ACTION", 8)
TIMEOUT_SHOT = _timeout("BRIDGE_TIMEOUT_SHOT", 15)
TIMEOUT_SHELL = _timeout("BRIDGE_TIMEOUT_SHELL", 15)

_ocr = None
_ocr_lock = threading.Lock()
_device_lock = threading.Lock()
_log_lock = threading.Lock()


class BadRequest(ValueError):
    pass


class AdbError(RuntimeError):
    def __init__(self, msg, rc=None):
        super().__init__(msg)
        self.rc = rc


class AdbTimeout(AdbError):
    pass


def log_event(endpoint, ms, status, error=None, extra=None):
    rec = {
        "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
        "endpoint": endpoint,
        "ms": int(ms),
        "status": status,
    }
    if error:
        rec["error"] = str(error)[:300]
    if extra:  # batch1: request_id/frame_id/save_state correlation
        rec.update({k: v for k, v in extra.items() if v is not None})
    try:
        with _log_lock:
            with open(LOG_PATH, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except OSError:
        pass  # logging must never break the bridge


def process_status():
    """Batch0: actual bridge file path/sha256, start time, switches."""
    import hashlib
    path = os.path.abspath(__file__)
    try:
        code = open(path, "rb").read()
        sha = hashlib.sha256(code).hexdigest()
    except Exception:
        sha = None
    return {"process": "bridge-" + BRIDGE_DEVICE, "path": path,
            "sha256": sha, "started_at_epoch": _PROCESS_STARTED_AT,
            "stepframe_enabled": bool(STEPFRAMES is not None
                                      and STEPFRAMES.enabled),
            "device": BRIDGE_DEVICE}


_ocr = None
_ocr_lock = threading.Lock()
OCR_ENGINE = os.environ.get("OCR_ENGINE", "v4cpu")


def get_ocr():
    global _ocr
    if _ocr is None:
        if OCR_ENGINE == "v6dml":
            from rapidocr import RapidOCR
            from rapidocr.utils.typings import ModelType
            try:
                eng = RapidOCR(params={"Global.log_level": "warning",
                                       "Det.model_type": ModelType.SMALL,
                                       "Rec.model_type": ModelType.SMALL,
                                       "EngineConfig.onnxruntime.use_dml": True})
                _smoke(eng)
            except Exception:
                eng = RapidOCR(params={"Global.log_level": "warning",
                                       "Det.model_type": ModelType.SMALL,
                                       "Rec.model_type": ModelType.SMALL,
                                       "EngineConfig.onnxruntime.use_dml": False})
            _ocr = ("v6", eng)
        else:
            from rapidocr_onnxruntime import RapidOCR
            _ocr = ("v4", RapidOCR())
    return _ocr


def _smoke(eng):
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (720, 1560), "white").save(buf, format="PNG")
    eng(buf.getvalue())


def warmup_ocr():
    """2 full-size + 1 region warmups BEFORE serving (tiny 64x32 is not enough:
    first full after tiny measured 0.92-1.17s vs steady ~0.49s)."""
    t0 = time.time()
    kind, eng = get_ocr()
    try:
        from PIL import Image
        for size in ((720, 1560), (720, 1560), (360, 260)):
            buf = io.BytesIO()
            Image.new("RGB", size, "white").save(buf, format="PNG")
            with _ocr_lock:
                _run(kind, eng, buf.getvalue())
    except Exception:
        pass
    log_event("warmup", (time.time() - t0) * 1000, 200)  # noqa: F821 (bridge.py)
    return True


def _run(kind, eng, img_bytes):
    if kind == "v6":
        r = eng(img_bytes)
        lines = []
        boxes = getattr(r, "boxes", None)
        txts = list(getattr(r, "txts", None) or [])
        scores = list(getattr(r, "scores", None) or [None] * len(txts))
        for i, text in enumerate(txts):
            box = boxes[i] if boxes is not None and i < len(boxes) else None
            if box is not None:
                xs = [float(p[0]) for p in box]; ys = [float(p[1]) for p in box]
                x, y = int(sum(xs) / len(xs)), int(sum(ys) / len(ys))
            else:
                x = y = -1
            lines.append({"text": text,
                          "score": round(float(scores[i]), 3) if scores[i] is not None else None,
                          "x": x, "y": y})
        return lines
    result, _ = eng(img_bytes)
    return [{"text": text, "score": round(float(score), 3),
             "x": int(sum(p[0] for p in box) / 4),
             "y": int(sum(p[1] for p in box) / 4)} for box, text, score in result or []]


_CD_RE = re.compile(r"(?<![\d:：])(\d{1,2})\s*[:：]?\s*[（(]?\s*(\d{2})\s*[）)]?\s*后开奖")


def ocr_lines(img_bytes, full_png=None):
    """Drop-in for bridge /ocr body after region/scale crop.
    Caller passes original full_png only for full-frame requests so the
    strip-retry can run on the same screenshot (no extra screencap)."""
    kind, eng = get_ocr()
    with _ocr_lock:
        lines = _run(kind, eng, img_bytes)
        if kind == "v6" and full_png is not None:
            txt = " ".join(l["text"] for l in lines if l["y"] > 350)
            panel = "福袋奖品" in txt or "超级福袋" in txt
            if panel and not _CD_RE.search(txt):
                from PIL import Image
                im = Image.open(io.BytesIO(full_png)).crop((0, 780, 720, 920))
                im = im.resize((im.width * 2, im.height * 2))
                buf = io.BytesIO(); im.save(buf, format="PNG")
                for l in _run(kind, eng, buf.getvalue()):
                    lines.append({"text": l["text"], "score": l["score"],
                                  "x": l["x"] // 2, "y": l["y"] // 2 + 780})
    return lines


def adb(*args, timeout=TIMEOUT_ACTION):
    """Run one adb command, serialized; raise on timeout/nonzero rc."""
    with _device_lock:
        try:
            r = subprocess.run(
                ["adb", "-s", SERIAL, *args],
                capture_output=True,
                timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            raise AdbTimeout(f"adb timeout after {timeout}s: {args[:2]}")
    if r.returncode != 0:
        raise AdbError(
            f"adb failed rc={r.returncode}: {r.stderr[:200]!r}", rc=r.returncode
        )
    return r


def screenshot_png():
    r = adb("exec-out", "screencap", "-p", timeout=TIMEOUT_SHOT)
    if not r.stdout.startswith(b"\x89PNG"):
        raise AdbError(f"screencap not PNG ({len(r.stdout)} bytes)")
    return r.stdout


# ---------- validation ----------
def _int_field(data, name, lo, hi):
    if name not in data:
        raise BadRequest(f"missing field: {name}")
    v = data[name]
    if isinstance(v, bool) or not isinstance(v, (int, float)) or int(v) != v:
        raise BadRequest(f"field {name} must be an integer")
    v = int(v)
    if not lo <= v <= hi:
        raise BadRequest(f"field {name}={v} out of range {lo}-{hi}")
    return v


def validate_tap(data):
    return (
        _int_field(data, "x", 0, SCREEN_W - 1),
        _int_field(data, "y", 0, SCREEN_H - 1),
    )


def validate_swipe(data):
    return (
        _int_field(data, "x1", 0, SCREEN_W - 1),
        _int_field(data, "y1", 0, SCREEN_H - 1),
        _int_field(data, "x2", 0, SCREEN_W - 1),
        _int_field(data, "y2", 0, SCREEN_H - 1),
        _int_field(data, "ms", 0, 5000) if "ms" in data else 300,
    )


def validate_key(data):
    return _int_field(data, "code", 0, 300)


def validate_shell(data):
    cmd = data.get("cmd")
    if not isinstance(cmd, str) or not cmd.strip() or len(cmd) > 500:
        raise BadRequest("field cmd must be a non-empty string <=500 chars")
    return cmd


def parse_ocr_params(query):
    q = parse_qs(query)
    region = q.get("region", [None])[0]
    try:
        scale = float(q.get("scale", ["1"])[0])
    except ValueError:
        raise BadRequest("scale must be a number")
    if not 0.1 <= scale <= 2.0:
        raise BadRequest("scale out of range 0.1-2.0")
    parsed_region = None
    if region is not None:
        parts = region.split(",")
        if len(parts) != 4:
            raise BadRequest("region must be x,y,w,h")
        try:
            ox, oy, w, h = (int(p) for p in parts)
        except ValueError:
            raise BadRequest("region must be integers x,y,w,h")
        if ox < 0 or oy < 0 or w <= 0 or h <= 0:
            raise BadRequest("region x,y>=0 and w,h>0 required")
        if ox + w > SCREEN_W or oy + h > SCREEN_H:
            raise BadRequest(
                f"region {region} exceeds screen {SCREEN_W}x{SCREEN_H}"
            )
        parsed_region = (ox, oy, w, h)
    return parsed_region, scale


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):  # quiet
        pass

    def _auth(self):
        return bool(TOKEN) and self.headers.get("X-Token") == TOKEN

    def _json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
        return code

    def _handle(self, fn):
        t0 = time.time()
        endpoint = urlparse(self.path).path
        status, error = 500, None
        self._b1_fields = {}  # batch1 frame correlation, set by /ocr
        try:
            if not self._auth():
                status = self._json({"error": "unauthorized"}, 401)
                return
            status = fn()
        except BadRequest as e:
            error = str(e)
            status = self._json({"error": error, **self._b1_fields}, 400)
        except AdbTimeout as e:
            error = str(e)
            status = self._json(
                {"error": error, "timeout": True, **self._b1_fields}, 504)
        except AdbError as e:
            error = str(e)
            status = self._json(
                {"error": error, "rc": e.rc, **self._b1_fields}, 502)
        except Exception as e:  # noqa: BLE001
            error = str(e)
            status = self._json({"error": error, **self._b1_fields}, 500)
        finally:
            log_event(endpoint, (time.time() - t0) * 1000, status, error,
                      extra=self._b1_fields)

    def do_GET(self):
        def fn():
            path = urlparse(self.path).path
            if path == "/health":
                # Health must not queue behind a 15s screencap on the
                # device lock and then hold the lock itself delaying
                # the next OCR (2026-12-31 20:31 /health took 17.6s
                # queued; memory pressure made every adb spawn slow).
                # If a device op is in flight, report busy without
                # touching adb; only probe when the lock is free.
                if not _device_lock.acquire(blocking=False):
                    body = {"ok": True, "device": SERIAL, "busy": True}
                else:
                    _device_lock.release()
                    try:
                        r = adb("shell", "echo", "ok", timeout=TIMEOUT_PROBE)
                        ok = r.stdout.strip() == b"ok"
                    except AdbError:
                        ok = False
                    body = {"ok": ok, "device": SERIAL}
                if STEPFRAMES is not None and STEPFRAMES.enabled:
                    body["stepframe"] = STEPFRAMES.stats()
                    body["process"] = process_status()
                return self._json(body)
            if path == "/shot":
                png = screenshot_png()
                self.send_response(200)
                self.send_header("Content-Type", "image/png")
                self.send_header("Content-Length", str(len(png)))
                self.end_headers()
                self.wfile.write(png)
                return 200
            if path == "/ocr":
                region, scale = parse_ocr_params(urlparse(self.path).query)
                # batch1: request_id is shared bridge<->runner (runner
                # sends X-Request-Id; bridge mints one otherwise)
                sf = STEPFRAMES if (STEPFRAMES is not None
                                    and STEPFRAMES.enabled) else None
                request_id = None
                if sf is not None:
                    request_id = (self.headers.get("X-Request-Id")
                                  or sf.new_request_id())
                t0 = time.time()
                try:
                    png = screenshot_png()
                except Exception as e:
                    if sf is not None:
                        rec = sf.capture_failed(request_id, e,
                                                captured_at=t0)
                        self._b1_fields = _stepframe.public_fields(rec)
                    raise
                captured_at = time.time()  # whole frame exists from here
                t1 = captured_at
                # Codex batch1.1: at whole-frame acquisition, allocate
                # request_id/captured_at and hand the ORIGINAL frame to
                # the async queue BEFORE any crop/scale/OCR conversion,
                # so a conversion failure still keeps the original.
                # Region requests are marked region (region metadata on
                # the whole-frame evidence), dual devices separate dirs.
                frame_rec = None
                if sf is not None:
                    if not request_id:
                        request_id = sf.new_request_id()
                    frame_rec = sf.enqueue(
                        png, request_id, captured_at=captured_at,
                        frame_kind="region" if region else "full",
                        region=region, device=BRIDGE_DEVICE)
                    self._b1_fields = _stepframe.public_fields(frame_rec)
                ox = oy = 0
                img = png
                if region or scale != 1:
                    try:
                        from PIL import Image

                        im = Image.open(io.BytesIO(png))
                        if region:
                            ox, oy, w, h = region
                            im = im.crop((ox, oy, ox + w, oy + h))
                        if scale != 1:
                            im = im.resize(
                                (
                                    max(1, int(im.width * scale)),
                                    max(1, int(im.height * scale)),
                                )
                            )
                        buf = io.BytesIO()
                        im.save(buf, format="PNG")
                        img = buf.getvalue()
                    except Exception as e:
                        if sf is not None and frame_rec is not None:
                            sf.note_ocr_result(
                                frame_rec["frame_id"], ok=False,
                                error="conversion_failed_original_kept:%s" % e)
                        raise
                try:
                    raw = ocr_lines(img, full_png=png if not region and scale == 1 else None)
                except Exception as e:
                    if sf is not None and frame_rec is not None:
                        sf.note_ocr_result(frame_rec["frame_id"],
                                           ok=False, error=e)
                    raise
                if sf is not None and frame_rec is not None:
                    sf.note_ocr_result(frame_rec["frame_id"], ok=True)
                lines = [{**l, "x": int(l["x"] / scale) + ox, "y": int(l["y"] / scale) + oy}
                         for l in raw]
                return self._json(
                    {
                        "shot_ms": int((t1 - t0) * 1000),
                        "ocr_ms": int((time.time() - t1) * 1000),
                        "lines": lines,
                        **self._b1_fields,
                    }
                )
            return self._json({"error": "not found"}, 404)

        self._handle(fn)

    def do_POST(self):
        def fn():
            n = int(self.headers.get("Content-Length", "0"))
            if n <= 0 or n > 65536:
                raise BadRequest("invalid Content-Length")
            try:
                data = json.loads(self.rfile.read(n) or b"{}")
            except json.JSONDecodeError:
                raise BadRequest("body must be JSON")
            if not isinstance(data, dict):
                raise BadRequest("body must be a JSON object")
            path = urlparse(self.path).path
            if path == "/tap":
                x, y = validate_tap(data)
                adb("shell", "input", "tap", str(x), str(y),
                    timeout=TIMEOUT_ACTION)
            elif path == "/swipe":
                x1, y1, x2, y2, ms = validate_swipe(data)
                adb("shell", "input", "swipe", str(x1), str(y1),
                    str(x2), str(y2), str(ms), timeout=TIMEOUT_ACTION)
            elif path == "/key":
                code = validate_key(data)
                adb("shell", "input", "keyevent", str(code),
                    timeout=TIMEOUT_ACTION)
            elif path == "/shell":
                cmd = validate_shell(data)
                r = adb("shell", cmd, timeout=TIMEOUT_SHELL)
                return self._json(
                    {"out": r.stdout.decode(errors="replace")[:2000]}
                )
            else:
                return self._json({"error": "not found"}, 404)
            return self._json({"ok": True})

        self._handle(fn)


class BridgeServer(ThreadingHTTPServer):
    daemon_threads = True


if __name__ == "__main__":
    if not TOKEN:
        raise SystemExit("set BRIDGE_TOKEN first")
    print(f"bridge v2.1 on {BIND}:{PORT}, device {SERIAL}, warming OCR...")
    warmup_ocr()
    print("OCR warm, serving")
    BridgeServer((BIND, PORT), Handler).serve_forever()
