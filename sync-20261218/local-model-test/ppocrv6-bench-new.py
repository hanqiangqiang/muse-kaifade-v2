import ctypes, time, os, sys, json, glob, statistics
sys.stdout.reconfigure(encoding="utf-8")
ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(), 0x4000)
os.environ["HTTP_PROXY"] = "http://127.0.0.1:7897"
os.environ["HTTPS_PROXY"] = "http://127.0.0.1:7897"
model = sys.argv[1] if len(sys.argv) > 1 else "small"      # small|medium
use_dml = len(sys.argv) > 2 and sys.argv[2] == "dml"
label = f"v6-{model}-{'dml' if use_dml else 'cpu'}"
imgs = sorted(glob.glob(r"C:\llm\ocr-test\imgs\*.jpg"))
assert len(imgs) == 10, imgs
import onnxruntime
print("ort", onnxruntime.__version__, onnxruntime.get_available_providers(), flush=True)
t0 = time.perf_counter()
from rapidocr import RapidOCR
from rapidocr.utils.typings import ModelType
mt = ModelType.MEDIUM if model == "medium" else ModelType.SMALL
params = {"Global.log_level": "warning",
          "Det.model_type": mt, "Rec.model_type": mt,
          "EngineConfig.onnxruntime.use_dml": use_dml}
eng = RapidOCR(params=params)
init_s = time.perf_counter() - t0
print(label, "init_s", round(init_s, 3), flush=True)
# warmup: first image twice, not counted
for i in range(2):
    t0 = time.perf_counter(); eng(imgs[0]); print("warmup", i, round(time.perf_counter()-t0, 3), flush=True)
rows = []
for rep in range(2):
    for p in imgs:
        t0 = time.perf_counter(); r = eng(p); dt = time.perf_counter() - t0
        txts = list(r.txts) if getattr(r, "txts", None) else []
        rows.append({"rep": rep, "img": os.path.basename(p), "s": round(dt, 4),
                     "txts": txts, "elapse": getattr(r, "elapse", None)})
        print(label, rep, os.path.basename(p), round(dt, 3), "n=", len(txts), flush=True)
times = sorted(x["s"] for x in rows)
def pct(q):
    import math
    k = max(1, math.ceil(q/100*len(times)))
    return times[k-1]
summary = {"label": label, "ort": onnxruntime.__version__,
           "providers": onnxruntime.get_available_providers(),
           "init_s": round(init_s, 3), "n": len(times),
           "p50": round(statistics.median(times), 4), "p95": pct(95),
           "min": times[0], "max": times[-1], "mean": round(statistics.mean(times), 4)}
print("SUMMARY", json.dumps(summary, ensure_ascii=False), flush=True)
out = {"summary": summary, "rows": rows}
with open(rf"C:\llm\ocr-test\results-{label}.json", "w", encoding="utf-8") as f:
    json.dump(out, f, ensure_ascii=False, indent=1)
print("WROTE", label)
