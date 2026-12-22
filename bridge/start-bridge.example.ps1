# Archived template of C:\fudai-xiaomi\bridge\start-bridge.ps1 (2026-12-22).
# The running script contains the bridge token in plain text, so it is NOT
# committed. This template reads the same token from the local token file
# (already on the machine, gitignored) instead.
$env:OCR_ENGINE='v6dml'
$env:BRIDGE_TOKEN=(Get-Content 'C:\fudai-xiaomi\runner\token.txt' -Raw).Trim()
$env:BRIDGE_PORT='8766'
$env:ADB_SERIAL='192.168.31.200:5555'
$env:BRIDGE_LOG='C:\fudai-xiaomi\bridge\bridge.jsonl'
& 'C:\llm\ocr-test\venv\Scripts\python.exe' 'C:\fudai-xiaomi\bridge\bridge.py'
