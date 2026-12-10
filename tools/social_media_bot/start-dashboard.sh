#!/usr/bin/env bash
# Start the phone-farm dashboard on macOS/Linux.
# macOS/Linux counterpart of start-dashboard.bat (that one is Windows-only).
#
# Usage:
#   ./start-dashboard.sh
#   ./start-dashboard.sh --manifest rack-lab.json --workers 4
#   ./start-dashboard.sh --host 0.0.0.0 --port 8080   (wajib GADS_DASHBOARD_TOKEN)
#
# Ctrl+C menghentikan dashboard. Script memakai .venv milik folder ini bila ada,
# supaya Appium-Python-Client tidak "hilang" karena interpreter berbeda.

set -u

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
cd "$SCRIPT_DIR" || exit 1

if [ -x "$SCRIPT_DIR/.venv/bin/python" ]; then
  PY="$SCRIPT_DIR/.venv/bin/python"
elif [ -x "$SCRIPT_DIR/.venv/bin/python3" ]; then
  PY="$SCRIPT_DIR/.venv/bin/python3"
elif command -v python3 >/dev/null 2>&1; then
  PY=$(command -v python3)
  echo "PERINGATAN: .venv tidak ditemukan, memakai $PY."
  echo "Aktifkan venv dulu: source .venv/bin/activate (lihat README bagian Instalasi)."
elif command -v python >/dev/null 2>&1; then
  PY=$(command -v python)
else
  echo "Python tidak ditemukan. Install Python 3.9+ lalu buat venv (lihat README)." >&2
  exit 1
fi

if [ ! -f "rack-01.json" ]; then
  echo "Catatan: rack-01.json belum ada; dashboard akan start dalam mode setup."
fi

# Port untuk teks petunjuk saja; argumen asli tetap diteruskan apa adanya.
PORT=8080
prev=""
for arg in "$@"; do
  case "$arg" in
    --port=*) PORT=${arg#*=} ;;
    *) [ "$prev" = "--port" ] && PORT=$arg ;;
  esac
  prev=$arg
done
HOST=127.0.0.1
prev=""
for arg in "$@"; do
  case "$arg" in
    --host=*) HOST=${arg#*=} ;;
    *) [ "$prev" = "--host" ] && HOST=$arg ;;
  esac
  prev=$arg
done

echo "Menjalankan dashboard dengan $PY ..."
echo "Buka http://$HOST:$PORT  (Ctrl+C untuk berhenti)"
exec "$PY" dashboard.py --manifest rack-01.json --workers 3 "$@"
