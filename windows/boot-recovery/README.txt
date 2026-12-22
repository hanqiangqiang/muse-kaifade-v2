Fudai boot recovery - installed 2026-12-18
==========================================
Incident: 2026-12-18 05:21 Windows reboot. Bridge/runner/watchdog scheduled tasks were
LogonTrigger + Interactive only, so nothing ran until user logon 08:12; Huawei drawing
stopped about 2h56m. Tailscale daemon DID auto-start 05:22 (session 0, Automatic).
GameViewerService was not Automatic until changed 08:17:22.

UU-FIRST RULE (user order 2026-12-18): before any planned Windows restart, first make
sure UU (GameViewer) is logged in and the user can actually remote-connect. After the
restart, confirm UU connects, phones reconnect and drawing resumed; only then call it
recovered. Never plan a restart while UU login/remote-connect is unconfirmed.

What was changed (all reversible):
1. Tasks FudaiBridge, FudaiRunner, FudaiWatchdog, FudaiXiaomiBridge, FudaiXiaomiRunner,
   FudaiXiaomiWatchdog: principal Interactive -> S4U (runs pre-logon in session 0, same
   pattern FudaiBoard already used), BootTrigger added (bridge 90s, watchdog 2m, runner 3m),
   LogonTrigger kept, MultipleInstances=IgnoreNew, RestartOnFailure 999 x 1m,
   StartWhenAvailable, no execution time limit, allow on batteries.
2. New task FudaiBootRecovery (S4U, Highest, BootTrigger 45s + LogonTrigger):
   runs C:\fudai\boot-recovery\boot_recovery.ps1 which ensures Tailscale +
   GameViewerService Automatic/running, adb connect both phones, clears provably stale
   runner.lock/device_lock (dead pid or pid reused by non-runner process; live runner
   locks and fresh-heartbeat locks are never touched), health-checks bridges 8765/8766
   (HTTP 401 without token = alive) and starts bridge -> watchdog -> runner tasks in order.
   It never kills a live process. Log: C:\fudai\logs\boot-recovery-YYYYMMDD.log
3. No draw parameters, no runner/bridge code changed.

Rollback: re-register tasks from XML backups in
C:\fudai\boot-recovery\backup-20261218\ (Register-ScheduledTask -Xml), and
Unregister-ScheduledTask FudaiBootRecovery.

Note: Xiaomi runner is started the same way its logon trigger always did; its own
charging/WiFi/in-use guards still decide whether it actually draws.
Note: UU GUI/Server run in the user session; pre-logon unattended UU access is NOT
proven by service state alone - user must confirm by actually connecting.
