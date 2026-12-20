# -*- coding: utf-8 -*-
import os, sys, time
sys.stdout.reconfigure(encoding="utf-8")
for root in [r"C:\fudai\state", r"C:\fudai\logs", r"C:\fudai-xiaomi\state", r"C:\fudai-xiaomi\logs", r"C:\llm"]:
    print("==", root)
    if not os.path.isdir(root):
        print("  MISSING"); continue
    items=[]
    for n in os.listdir(root):
        p=os.path.join(root,n)
        try:
            st=os.stat(p); items.append((st.st_mtime, n, st.st_size, os.path.isdir(p)))
        except Exception as e: print("  err",n,e)
    for mt,n,sz,isdir in sorted(items, reverse=True)[:25]:
        print(time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(mt)), sz, n+("/" if isdir else ""))
