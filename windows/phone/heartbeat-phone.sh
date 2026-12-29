#!/system/bin/sh
# Huawei phone-side heartbeat logger, installed 2026-12-25 at user's request.
# Runs on the phone itself (adb shell setsid / Termux), writes one line/minute
# to shared storage so it survives Windows/cloud disconnects.
# Purpose: next disconnect, distinguish phone reboot (log stops, uptime resets,
# boot_id changes) vs adbd/5555 stopping (log keeps writing, adb5555=closed)
# vs Wi-Fi loss (ips/ping change) vs logger killed (log stops, uptime continuous).
# It only records; without root/shell privilege it cannot restart adbd.

LOG_DIR="/sdcard/huawei-log"
LOG_FILE="$LOG_DIR/heartbeat.log"
mkdir -p "$LOG_DIR" 2>/dev/null

# single instance guard
PID_FILE="$LOG_DIR/heartbeat.pid"
if [ -f "$PID_FILE" ]; then
  old=$(cat "$PID_FILE" 2>/dev/null)
  if [ -n "$old" ] && [ "$old" != "$$" ] && kill -0 "$old" 2>/dev/null; then
    exit 0
  fi
fi
echo $$ > "$PID_FILE"

command -v termux-wake-lock >/dev/null 2>&1 && termux-wake-lock

rotate() {
  size=$(stat -c %s "$LOG_FILE" 2>/dev/null || echo 0)
  if [ "$size" -gt 5242880 ] 2>/dev/null; then
    mv -f "$LOG_FILE" "$LOG_FILE.1" 2>/dev/null
  fi
}


# batch7-fields-begin
# 7.3 加两项: fg_app(前台包名)+storage_free_mb(存储剩余MB)。
# 开关 batch7_enabled 同名读配置: 环境变量 BATCH7_ENABLED=1/true,
# 或脚本同目录 batch7.conf 里 batch7_enabled=1/true/yes; 关=旧行原样。
# 采集超时3秒, 失败/解析不到写 unknown, 旧字段不丢。命令为候选
# (dumpsys activity/window, df -k), 华为实测可用性未验证(见WIRED-board)。
batch7_enabled() {
  case "$BATCH7_ENABLED" in 1|true|yes) return 0 ;; esac
  _conf="$(dirname "$0")/batch7.conf"
  [ -f "$_conf" ] && grep -Eq '^[[:space:]]*batch7_enabled[[:space:]]*=[[:space:]]*(1|true|yes)[[:space:]]*$' "$_conf" 2>/dev/null
}
collect_fg_app() {
  _out=$(timeout 3 dumpsys activity activities 2>/dev/null | grep -m1 -E 'topResumedActivity|mResumedActivity')
  [ -z "$_out" ] && _out=$(timeout 3 dumpsys window windows 2>/dev/null | grep -m1 -E 'mCurrentFocus|mFocusedApp')
  _pkg=$(printf '%s' "$_out" | tr ' {}' '\n\n\n' | grep -E '^[a-zA-Z][a-zA-Z0-9_]*(\.[a-zA-Z0-9_]+){2,}/' | head -n 1 | cut -d/ -f1)
  case "$_pkg" in *[!a-zA-Z0-9_.]*|"") echo unknown ;; *) echo "$_pkg" ;; esac
}
collect_storage_free_mb() {
  _kb=$(timeout 3 df -k /sdcard 2>/dev/null | awk 'NR>1{kb=$4} END{print kb}')
  case "$_kb" in *[!0-9]*|"")
    _kb=$(timeout 3 df -k /data 2>/dev/null | awk 'NR>1{kb=$4} END{print kb}') ;;
  esac
  case "$_kb" in *[!0-9]*|"") echo unknown ;; *) echo $((_kb / 1024)) ;; esac
}
phone_extra_fields() {
  if batch7_enabled; then
    printf ' fg_app=%s storage_free_mb=%s' "$(collect_fg_app)" "$(collect_storage_free_mb)"
  fi
}
# batch7-fields-end

prev_adb="unknown"
echo "$(date '+%F %T %z') logger_start pid=$$ boot_id=$(cat /proc/sys/kernel/random/boot_id 2>/dev/null) boot_reason=$(getprop sys.boot.reason 2>/dev/null)" >> "$LOG_FILE"

while true; do
  rotate
  ts=$(date '+%F %T %z')
  up=$(cut -d. -f1 /proc/uptime 2>/dev/null)
  boot_id=$(cat /proc/sys/kernel/random/boot_id 2>/dev/null)
  ips=$(ip -4 -o addr show 2>/dev/null | awk '{print $2":"$4}' | tr '\n' ',' )
  [ -z "$ips" ] && ips="unknown"

  if ss -tln 2>/dev/null | grep -q ':5555 '; then adb_state="open"; else adb_state="closed"; fi
  if ping -c 1 -W 2 192.168.31.1 >/dev/null 2>&1; then gw="ok"; else gw="fail"; fi
  if ping -c 1 -W 3 100.72.116.52 >/dev/null 2>&1; then win="ok"; else win="fail"; fi
  batt=$(dumpsys battery 2>/dev/null | grep -E 'level:|status:|AC powered|USB powered' | tr -d ' \n' | cut -c1-80)
  [ -z "$batt" ] && batt="unknown"

  echo "$ts uptime_s=$up boot_id=$boot_id adb5555=$adb_state ping_gateway=$gw ping_windows=$win ips=$ips battery=$batt$(phone_extra_fields)" >> "$LOG_FILE"
  if [ "$adb_state" != "$prev_adb" ] && [ "$prev_adb" != "unknown" ]; then
    echo "$ts EVENT adb5555 $prev_adb->$adb_state uptime_s=$up boot_id=$boot_id" >> "$LOG_FILE"
  fi
  prev_adb="$adb_state"
  sync
  sleep 60
done
