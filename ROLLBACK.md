# Rollback
List versions: git tag / git log --oneline
Rollback files: git checkout <tag> -- runner.py watchdog.py browse.py config.json
Then verify MD5 and restart runner only when not guarding.
Every deployment: commit with message, tag deployed-YYYYMMDD-HHMM.
