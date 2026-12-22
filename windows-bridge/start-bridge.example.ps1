# Archived template of C:\fudai-bridge\start-bridge.ps1 (2026-12-22).
# The running script contains the bridge token in plain text, so it is NOT
# committed. Before deploying this template, put the token in
# C:\fudai-bridge\.token (local only, never commit it), or set BRIDGE_TOKEN
# in the environment.
$env:OCR_ENGINE='v6dml'
if (Test-Path 'C:\fudai-bridge\.token') {
  $env:BRIDGE_TOKEN=(Get-Content 'C:\fudai-bridge\.token' -Raw).Trim()
}
if (-not $env:BRIDGE_TOKEN) { throw 'BRIDGE_TOKEN not set and C:\fudai-bridge\.token missing' }
$env:BRIDGE_BIND='127.0.0.1'
$env:ADB_SERIAL='192.168.31.219:5555'
& 'C:\llm\ocr-test\venv\Scripts\python.exe' 'C:\fudai-bridge\bridge.py' >> 'C:\fudai-bridge\bridge.log' 2>> 'C:\fudai-bridge\bridge.err'
