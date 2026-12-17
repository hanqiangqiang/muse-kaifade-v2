import ast, pathlib
src = pathlib.Path(__file__).with_name("runner.py").read_text(encoding="utf-8")
tree = ast.parse(src)
fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "join_decision")
ns = {}; exec(compile(ast.Module([fn], []), "runner.py", "exec"), ns)
f = ns["join_decision"]
assert f(549) == "queue", f(549)   # 08:20锁房轮: 必须记队列绝不点
assert f(301) == "queue"
assert f(300) == "wait"
assert f(271) == "wait"  # 2026-12-15四家汇总: 返房提前300秒
assert f(218) == "wait"
assert f(180) == "join"
assert f(157) == "join"
assert f(25) == "join"
assert f(24) == "too_late"
assert f(1) == "too_late"
assert f(None) == "unknown"
print("join_decision tests OK: 549->queue, 218->wait, 157->join, 1->too_late")
