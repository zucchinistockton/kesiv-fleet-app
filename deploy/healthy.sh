#!/bin/bash
# Wait until the app answers, at most 30 seconds.
for _ in $(seq 60); do
  curl -fsS -m 2 http://127.0.0.1:8000/api/v1/health >/dev/null 2>&1 && exit 0
  sleep 0.5
done
echo "kesiv-fleet does not answer. Its last log lines:" >&2
journalctl -u kesiv-fleet -n 20 --no-pager >&2
exit 1
