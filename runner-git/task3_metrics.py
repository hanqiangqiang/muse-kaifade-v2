"""Task3: bind records to screenshots; efficiency by usable time.
Read-only over actions log; writes bound summary JSON. No phone actions.
Usable time = golden windows (08:00-15:00, 20:00-01:30) intersected with
log span, minus gaps >600s with no log activity (unavailable/stopped).
"""
import json, os, sys, datetime

def parse_ts(v):
    if isinstance(v,(int,float)): return float(v)
    if not v: return None
    try: return datetime.datetime.fromisoformat(str(v).replace("Z","+00:00")).timestamp()
    except Exception: return None

def golden_secs(t0,t1):
    total=0.0; d=datetime.datetime.fromtimestamp(t0).date()-datetime.timedelta(days=1)
    while d<=datetime.datetime.fromtimestamp(t1).date():
        for a,b in [((8,0),(15,0)),((20,0),(25,30))]:
            s=datetime.datetime(d.year,d.month,d.day)+datetime.timedelta(hours=a[0],minutes=a[1])
            e=datetime.datetime(d.year,d.month,d.day)+datetime.timedelta(hours=b[0],minutes=b[1])
            total+=max(0.0,min(t1,e.timestamp())-max(t0,s.timestamp()))
        d+=datetime.timedelta(days=1)
    return total

def main(day=None, base=r"C:\fudai"):
    day=day or datetime.date.today().strftime("%Y%m%d")
    path=os.path.join(base,"logs",f"actions-{day}.jsonl")
    rows=[]
    if os.path.exists(path):
        for line in open(path,encoding="utf-8",errors="ignore"):
            try: r=json.loads(line)
            except Exception: continue
            r["_ts"]=parse_ts(r.get("ts_start") or r.get("ts") or r.get("time") or r.get("epoch"))
            if r["_ts"]: rows.append(r)
    rows.sort(key=lambda r:r["_ts"])
    shots=[r for r in rows if r.get("shot_path")]
    bound=[]
    for s in shots:
        room=s.get("room") or s.get("host") or ""
        cand=[r for r in rows if r is not s and (r.get("room") or r.get("host") or "")==room
              and abs(r["_ts"]-s["_ts"])<=900]
        def score(r):
            bonus=0 if any(k in str(r.get("action",""))+str(r.get("result","")) for k in ("参加","确认","joined","confirmed")) else 10000
            return bonus+abs(r["_ts"]-s["_ts"])
        best=min(cand,key=score) if cand else None
        bound.append({"shot_path":s.get("shot_path"),"shot_confirmed":s.get("shot_confirmed"),
          "room":room,"shot_ts":s["_ts"],"round_uid":s.get("round_uid") or (best or {}).get("round_uid"),
          "bound":best is not None,"bound_action":(best or {}).get("action"),
          "bound_ts":(best or {}).get("ts_start") or (best or {}).get("ts"),"delta_secs":abs(best["_ts"]-s["_ts"]) if best else None})
    joined=sum(1 for r in rows if "参加成功" in str(r.get("action",""))+str(r.get("result","")))
    confirmed=sum(1 for r in rows if r.get("shot_confirmed") is True)
    usable=0.0
    if rows:
        usable=golden_secs(rows[0]["_ts"],rows[-1]["_ts"])
        for a,b in zip(rows,rows[1:]):
            gap=b["_ts"]-a["_ts"]
            if gap>600: usable-=golden_secs(a["_ts"],b["_ts"])
        usable=max(0.0,usable)
    out={"day":day,"generated_at":datetime.datetime.now().astimezone().isoformat(),
      "log":path,"rows":len(rows),"shots":len(shots),"bound_shots":sum(b["bound"] for b in bound),
      "unbound_shots":sum(not b["bound"] for b in bound),"bound":bound,
      "joined_markers":joined,"confirmed_shots":confirmed,
      "usable_secs":round(usable,1),"usable_hours":round(usable/3600,3),
      "confirmed_per_usable_hour":round(confirmed/(usable/3600),3) if usable else None,
      "definition":"golden 08-15/20-01:30 intersect log span minus >600s inactivity gaps"}
    dest=os.path.join(base,"state",f"task3-bound-{day}.json")
    os.makedirs(os.path.dirname(dest),exist_ok=True)
    json.dump(out,open(dest,"w",encoding="utf-8"),ensure_ascii=False,indent=1)
    print(json.dumps({k:out[k] for k in out if k!="bound"},ensure_ascii=False))
    print("WROTE",dest)
    return out
if __name__=="__main__":
    main(sys.argv[1] if len(sys.argv)>1 else None)
