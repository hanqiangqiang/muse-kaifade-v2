# wait safe: not guarding, queue not soon
for($i=0;$i -lt 90;$i++){
  $raw = Get-Content C:\fudai\state\status-now.json -Raw -Encoding UTF8
  if($raw -notmatch '守房等开奖'){ break }
  Start-Sleep 10
}
New-Item -ItemType File C:\fudai\state\stop -Force | Out-Null
for($i=0;$i -lt 36;$i++){
  Start-Sleep 5
  $tail = Get-Content C:\fudai\logs\actions-20261213.jsonl -Tail 2 -Encoding UTF8
  if($tail -match 'runner'){ break }
}
Start-Sleep 3
Remove-Item C:\fudai\state\stop -Force -ErrorAction SilentlyContinue
Remove-Item C:\fudai\state\runner.lock -Force -ErrorAction SilentlyContinue
Start-ScheduledTask -TaskName FudaiRunner
Start-Sleep 15
Get-Content C:\fudai\logs\actions-20261213.jsonl -Tail 4 -Encoding UTF8
