#!/bin/sh
# Each replica writes to its own directory. Only Vault opens the active file.
set -eu
cd /vault/audit
while sleep 60; do
  [ -s audit.log ] || continue
  today=$(date -u +%F)
  modified=$(date -ur audit.log +%F)
  size=$(stat -c %s audit.log)
  if [ "$modified" = "$today" ] && [ "$size" -lt 33554432 ] && [ -f ".opened-$today" ]; then
    continue
  fi
  pid=$(pidof vault) || continue
  suffix=$(date -u +%Y%m%dT%H%M%SZ)
  mv audit.log "audit.$suffix.log"
  kill -HUP "$pid"
  rm -f .opened-*
  touch ".opened-$today"
  # Keep at most 30 days and 48 segments per replica.
  find . -name 'audit.*.log' -mtime +29 -exec rm -f '{}' ';'
  ls -1r audit.*.log | tail -n +49 | while IFS= read -r old; do rm -f "$old"; done
done
