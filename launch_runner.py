# -*- coding: utf-8 -*-
"""FudaiRunner launcher: archive runner stdout/stderr (2026-12-15).
2026-12-15 09:54 runner vanished with no stderr archived and no Windows
crash event, cause undeterminable. Appends child stdout+stderr to
C:/fudai/logs/runner-stdout-YYYYMMDD.log (append, never overwrite),
writes start/exit headers, exits with child code so RestartOnFailure works."""
import datetime, os, subprocess, sys
ROOT = r"C:udai"
LOG_DIR = os.environ.get("FUDAI_LOG_DIR") or os.path.join(ROOT, "logs")
SCRIPT = sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, "runner", "runner.py")
def main():
    os.makedirs(LOG_DIR, exist_ok=True)
    day = datetime.datetime.now().strftime("%Y%m%d")
    log_path = os.path.join(LOG_DIR, "runner-stdout-%s.log" % day)
    env = dict(os.environ, PYTHONUNBUFFERED="1", PYTHONIOENCODING="utf-8")
    with open(log_path, "a", encoding="utf-8") as f:
        f.write(chr(10) + "=== runner start %s launcher_pid=%s script=%s === " % (
            datetime.datetime.now().astimezone().isoformat(timespec="seconds"), os.getpid(), SCRIPT) + chr(10))
        f.flush()
        proc = subprocess.run([sys.executable, SCRIPT], stdout=f, stderr=subprocess.STDOUT,
                              cwd=os.path.dirname(SCRIPT) or None, env=env)
        f.write("=== runner exit %s exit_code=%s ===" % (
            datetime.datetime.now().astimezone().isoformat(timespec="seconds"), proc.returncode) + chr(10))
        f.flush()
    return proc.returncode
if __name__ == "__main__":
    sys.exit(main())
