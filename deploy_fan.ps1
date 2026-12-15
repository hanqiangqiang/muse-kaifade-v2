$ErrorActionPreference='Continue'
for($i=0;$i -lt 60;$i++){
  try{ $st=Get-Content C:\fudai\state\status-now.json -Raw -Encoding UTF8 | ConvertFrom-Json }catch{ $st=$null }
  $guard = $st -and ($st.doing -like '*守房*')
  $soon = $false
  if($st -and $st.queue){ foreach($q in $st.queue){ if(($q.draw - [DateTimeOffset]::Now.ToUnixTimeSeconds()) -lt 300){$soon=$true} } }
  if(-not $guard -and -not $soon){ break }
  Start-Sleep 10
}
Copy-Item C:\fudai\runner\runner.py ("C:\fudai\runner\runner.py.bak-"+(Get-Date -Format yyyyMMdd-HHmm)) -Force
New-Item -ItemType File C:\fudai\state\stop -Force | Out-Null
Start-Sleep 8
Copy-Item C:\fudai\runner\runner_new.py C:\fudai\runner\runner.py -Force
Remove-Item C:\fudai\state\stop -Force -ErrorAction SilentlyContinue
Remove-Item C:\fudai\state\runner.lock -Force -ErrorAction SilentlyContinue
Start-ScheduledTask -TaskName FudaiRunner
Start-Sleep 12
Get-Content C:\fudai\logs\actions-20261213.jsonl -Tail 3
Get-Content C:\fudai\state\status-now.json -Raw
