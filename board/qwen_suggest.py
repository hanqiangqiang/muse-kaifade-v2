#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""本地千问文字归一建议（低频、低优先级、错峰）。

只做房间/奖品名归一建议，不算数字、不看图。输出经程序校验
（落在已知主播/奖品词表、长度受限）才写 qwen_suggestions.json，
board_preprocess 采用前再校验一次；校验不过丢弃，规则结果兜底。
"""
import json, os, re, subprocess, sys, time

DATA = r"C:\fudai-board\board-data.json"
OUT = r"C:\fudai-board\qwen_suggestions.json"
MODEL = r"C:\llm\models\Qwen3-4B-Q4_K_M.gguf"
KNOWN = ["陈泽", "陈伯", "旭旭宝宝", "彩虹夫妇", "琦儿", "陈三废姐弟", "高芋芋",
         "秦磊", "国岳", "潮爸老刘", "刘媛媛", "贾乃亮", "孙坚", "巴图",
         "四火姐姐", "孙铱", "董先生", "小小101"]
PRIZE_OK = re.compile(r"^(iPhone\d+(ProMax|Pro|Plus)?|苹果\d+(ProMax|Pro)?|iPad|MacBook|红米.+|小米.+|华为.+|会员红包)$")


def main():
    try:
        data = json.load(open(DATA, encoding="utf-8"))
    except Exception:
        print("no board-data"); return
    raw = set()
    for dev in data["devices"].values():
        for r in dev.get("merged_rounds") or []:
            for k in ("room", "prize"):
                v = str(r.get(k) or "").strip()
                if v and (len(v) > 14 or "…" in v or "..." in v or "）" in v):
                    raw.add(v[:60])
    raw = sorted(raw)[:30]
    if not raw:
        print("nothing to normalize"); return
    prompt = ("/no_think 你是文本归一助手。下面是直播间名和奖品名的识图原文，"
              "逐条给出干净的显示名：房间名只留主播名加必要后缀，奖品只留奖品名。"
              "只输出JSON对象，键是原文、值是显示名，不要解释。\n"
              + json.dumps(raw, ensure_ascii=False))
    t0 = time.time()
    try:
        p = subprocess.run(
            ["llama-cli", "-m", MODEL, "-ngl", "99", "-c", "4096", "-t", "4",
             "--prio", "-1", "-p", prompt, "-n", "600", "--temp", "0",
             "--no-display-prompt"],
            capture_output=True, timeout=300)
        out = p.stdout.decode("utf-8", "replace")
    except Exception as e:
        print("qwen fail", type(e).__name__); return
    m = re.search(r"\{.*\}", out, re.S)
    sug = {}
    if m:
        try:
            cand = json.loads(m.group(0))
        except Exception:
            cand = {}
        for k, v in (cand.items() if isinstance(cand, dict) else []):
            v = str(v).strip()
            if k not in raw or not v or len(v) > 24:
                continue
            if any(h in v for h in KNOWN) or PRIZE_OK.match(v.replace(" ", "")):
                sug[k] = v
    tmp = OUT + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"generated_at": time.strftime("%Y-%m-%dT%H:%M:%S+08:00"),
                   "map": sug, "asked": len(raw)}, f, ensure_ascii=False)
    os.replace(tmp, OUT)
    print("asked", len(raw), "accepted", len(sug),
          "secs", round(time.time() - t0, 1))


if __name__ == "__main__":
    main()
