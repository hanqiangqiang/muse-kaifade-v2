Remove-Item C:\fudai\state\stop -Force -ErrorAction SilentlyContinue
Start-ScheduledTask -TaskName FudaiRunner
