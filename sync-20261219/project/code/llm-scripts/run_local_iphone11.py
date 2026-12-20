import subprocess, pathlib
brief=pathlib.Path(r"C:\llm\iphone11-brief.txt").read_text(encoding="utf-8")
prompt="只核实下面简报：1)数字/时间/设备名有没有自相矛盾；2)有没有把判断写成事实；3)代码表达有没有错。逐条列，无问题写无。不要提修法。\n\n"+brief
pathlib.Path(r"C:\llm\iphone11-verify-prompt.txt").write_text(prompt,encoding="utf-8")
r=subprocess.run(["llama-cli","-m",r"C:\llm\models\Qwen3-4B-Q4_K_M.gguf","-ngl","99","-c","8192","-t","4","--prio","-1","--temp","0","-n","800","-f",r"C:\llm\iphone11-verify-prompt.txt","--no-display-prompt"],capture_output=True,text=True,encoding="utf-8",errors="replace",timeout=600)
pathlib.Path(r"C:\llm\iphone11-verify-out.txt").write_text(r.stdout+"\n---ERR---\n"+r.stderr,encoding="utf-8")
print(r.returncode, len(r.stdout))
