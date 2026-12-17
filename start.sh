#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

echo "Vantage — starting on http://127.0.0.1:8080"
echo "Vantage — מפעיל על http://127.0.0.1:8080"

if ! command -v python3 >/dev/null 2>&1; then
  echo "python3 is required."
  exit 1
fi

if [ ! -d .venv ]; then
  echo "Creating virtual environment..."
  python3 -m venv .venv
fi

# shellcheck disable=SC1091
source .venv/bin/activate
echo "Installing Python dependencies..."
python -m pip install --upgrade pip >/dev/null
python -m pip install -r requirements.txt

if python - <<'PY'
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
  :
else
  echo "Port 8080 is already in use. Stop the other process and try again."
  exit 1
fi

echo "Open http://localhost:8080"
exec python -m uvicorn backend.app.main:app --host 127.0.0.1 --port 8080
