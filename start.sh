#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

echo "[1/6] Checking Python 3.11+ ..."
PY=""
if command -v python3 >/dev/null 2>&1 && python3 -c 'import sys; raise SystemExit(0 if sys.version_info>=(3,11) else 1)'; then
  PY="python3"
elif command -v python >/dev/null 2>&1 && python -c 'import sys; raise SystemExit(0 if sys.version_info>=(3,11) else 1)'; then
  PY="python"
else
  echo "ERROR: Python 3.11+ is required."
  exit 1
fi
echo "    Using $PY"

if [ ! -d .venv ]; then
  echo "[2/6] Creating the virtual environment ..."
  "$PY" -m venv .venv
else
  echo "[2/6] Virtual environment already exists."
fi
# shellcheck disable=SC1091
source .venv/bin/activate

echo "[3/6] Installing dependencies from requirements.txt ..."
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
python -c "import fastapi,uvicorn,httpx,bs4,PIL,pypdf,dns,multipart,ddgs"

if ! python - <<'PY'
import socket
s = socket.socket()
try:
    s.bind(("127.0.0.1", 8080))
except OSError:
    raise SystemExit(1)
finally:
    s.close()
PY
then
  echo "ERROR: Port 8080 is already in use. Stop the other process and try again."
  exit 1
fi

mkdir -p data
LOG="data/vantage-server.log"
echo "[4/6] Starting Vantage at http://localhost:8080"
python -m uvicorn backend.app.main:app --host 127.0.0.1 --port 8080 >"$LOG" 2>&1 &
pid=$!
cleanup() { kill "$pid" >/dev/null 2>&1 || true; }
trap cleanup EXIT INT TERM

echo "[5/6] Waiting for /api/health ..."
ok=0
for _ in $(seq 1 40); do
  if python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/api/health', timeout=2).read()" >/dev/null 2>&1; then
    ok=1
    break
  fi
  if ! kill -0 "$pid" >/dev/null 2>&1; then
    echo "ERROR: the server exited early."
    tail -n 40 "$LOG" || true
    exit 1
  fi
  sleep 0.5
done
if [ "$ok" != "1" ]; then
  echo "ERROR: http://localhost:8080/api/health did not respond."
  tail -n 40 "$LOG" || true
  exit 1
fi

echo "[6/6] Opening http://localhost:8080"
if command -v xdg-open >/dev/null 2>&1; then
  xdg-open "http://localhost:8080" >/dev/null 2>&1 || true
elif command -v open >/dev/null 2>&1; then
  open "http://localhost:8080" >/dev/null 2>&1 || true
fi
echo "Vantage is running at http://localhost:8080"
echo "Press Ctrl+C to stop."
wait "$pid"
