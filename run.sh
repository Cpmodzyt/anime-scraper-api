#!/usr/bin/env bash
# Start the API. Override with: PORT=9000 HOST=0.0.0.0 ./run.sh
set -euo pipefail
cd "$(dirname "$0")"

HOST="${HOST:-127.0.0.1}"
PORT="${PORT:-8000}"

if ! python3 -c "import fastapi, curl_cffi, bs4, lxml, cryptography, cloudscraper" 2>/dev/null; then
  echo "Missing dependencies. Installing..."
  if ! pip install -q -r requirements.txt 2>/dev/null; then
    pip install -q --break-system-packages -r requirements.txt
  fi
fi

echo "Serving on http://${HOST}:${PORT}  (docs at /docs)"
exec python3 -m uvicorn app.main:app --host "$HOST" --port "$PORT" "$@"
