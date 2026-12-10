#!/usr/bin/env bash
# Start one Appium server per phone on macOS/Linux.
# macOS/Linux counterpart of start-appium.bat (that one is Windows-only).
#
# Usage:
#   ./start-appium.sh                          -> ports 4723 4724 4725
#   ./start-appium.sh 4723                     -> only 4723
#   ./start-appium.sh 4723 4724 4725 4726      -> explicit list
#   ./start-appium.sh --host 0.0.0.0 4723      -> listen on all interfaces
#
# Every server runs in the background (nohup) and writes appium-<port>.log
# next to this script. Stop them with:  kill $(cat appium-<port>.pid)

set -u

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
HOST=127.0.0.1
READY_TIMEOUT=30
PORTS=()

usage() {
  sed -n '3,12p' "$0" | sed 's/^# \{0,1\}//'
}

while [ $# -gt 0 ]; do
  case "$1" in
    -h|--help)      usage; exit 0 ;;
    --host)         [ $# -ge 2 ] || { echo "--host butuh nilai" >&2; exit 2; }; HOST=$2; shift 2 ;;
    --host=*)       HOST=${1#*=}; shift ;;
    --ready-timeout) [ $# -ge 2 ] || { echo "--ready-timeout butuh nilai" >&2; exit 2; }; READY_TIMEOUT=$2; shift 2 ;;
    --ready-timeout=*) READY_TIMEOUT=${1#*=}; shift ;;
    -*)             echo "Opsi tidak dikenal: $1" >&2; exit 2 ;;
    *)              PORTS+=("$1"); shift ;;
  esac
done

if [ ${#PORTS[@]} -eq 0 ]; then
  PORTS=(4723 4724 4725)
fi

for p in "${PORTS[@]}"; do
  case "$p" in
    ''|*[!0-9]*) echo "Port tidak valid: '$p'" >&2; exit 2 ;;
  esac
done

if ! command -v appium >/dev/null 2>&1; then
  echo "appium tidak ditemukan. Install Node.js LTS lalu jalankan:"
  echo "    npm install -g appium"
  exit 1
fi

echo "APPIUM_HOME=${APPIUM_HOME:-$HOME/.appium}"
echo "ANDROID_HOME=${ANDROID_HOME:-}"
echo "ANDROID_SDK_ROOT=${ANDROID_SDK_ROOT:-}"
echo "JAVA_HOME=${JAVA_HOME:-}"
echo

if [ -z "${ANDROID_HOME:-}" ] && [ -z "${ANDROID_SDK_ROOT:-}" ]; then
  echo "PERINGATAN: ANDROID_HOME dan ANDROID_SDK_ROOT kosong di shell ini."
  echo "Appium akan gagal dengan pesan \"Neither ANDROID_HOME nor ANDROID_SDK_ROOT\"."
  echo "Tambahkan ke ~/.zshrc, contoh:"
  echo "    export ANDROID_HOME=\"\$HOME/Library/Android/sdk\""
  echo "    export PATH=\"\$ANDROID_HOME/platform-tools:\$PATH\""
  echo
fi
if [ -z "${JAVA_HOME:-}" ] && ! command -v java >/dev/null 2>&1; then
  echo "PERINGATAN: JAVA_HOME kosong dan 'java' tidak ada di PATH."
  echo "Driver uiautomator2 juga membutuhkan JDK 17+."
  echo
fi

started=()
pids=()

for p in "${PORTS[@]}"; do
  log="$SCRIPT_DIR/appium-$p.log"
  pidfile="$SCRIPT_DIR/appium-$p.pid"

  if lsof -nP -iTCP:"$p" -sTCP:LISTEN >/dev/null 2>&1; then
    echo "Port $p sudah dipakai, dilewati (lihat: lsof -nP -iTCP:$p -sTCP:LISTEN)."
    continue
  fi

  echo "Starting Appium on port $p ..."
  nohup appium --address "$HOST" -p "$p" >"$log" 2>&1 &
  pid=$!
  echo "$pid" >"$pidfile"
  started+=("$p")
  pids+=("$pid")
done

if [ ${#started[@]} -eq 0 ]; then
  echo "Tidak ada server baru yang dijalankan."
  exit 0
fi

status_ok=0
status_bad=0
for i in "${!started[@]}"; do
  p=${started[$i]}
  pid=${pids[$i]}
  log="$SCRIPT_DIR/appium-$p.log"
  ready=0
  deadline=$(( $(date +%s) + READY_TIMEOUT ))
  while [ "$(date +%s)" -lt "$deadline" ]; do
    if ! kill -0 "$pid" 2>/dev/null; then
      break
    fi
    if curl -fsS "http://$HOST:$p/status" 2>/dev/null | grep -qE '"ready":[[:space:]]*true'; then
      ready=1
      break
    fi
    sleep 0.5
  done

  if [ "$ready" = 1 ]; then
    echo "  [OK]   $p siap  pid=$pid  log=$log"
    status_ok=$((status_ok + 1))
  elif kill -0 "$pid" 2>/dev/null; then
    echo "  [..]   $p belum siap (masih start)  pid=$pid  log=$log"
    echo "         Cek manual: curl http://$HOST:$p/status"
  else
    echo "  [FAIL] $p proses berhenti  log=$log"
    # error pertama biasanya paling informatif, bukan baris terakhir stack trace
    grep -m3 -E 'Error|error:|Cannot|cannot|not found|EACCES|EPERM' "$log" 2>/dev/null \
      | sed 's/^/         /'
    # hanya tambahkan ekor log kalau isinya panjang (stack trace Node.js)
    log_lines=$(wc -l <"$log" 2>/dev/null || echo 0)
    if [ "${log_lines:-0}" -gt 8 ]; then
      tail -3 "$log" 2>/dev/null | sed 's/^/         /'
    fi
    status_bad=$((status_bad + 1))
  fi
done

echo
echo "Appium untuk port: ${started[*]}"
echo "Stop: kill \$(cat $SCRIPT_DIR/appium-<port>.pid)"
[ "$status_bad" -eq 0 ] || exit 1
