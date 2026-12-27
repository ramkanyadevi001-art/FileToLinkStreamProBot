#!/usr/bin/env bash
# Real-Telegram download timing. Usage: bench/real.sh <app_dir> <label> [VAR=value ...]
# needs TEST_* in the environment; files f<name>.bin and m<name>.pkl in $REAL_DIR
set -u
here=$(cd "$(dirname "$0")" && pwd); dir=$1; label=$2; shift 2
REAL=${REAL_DIR:-/tmp/real}; PY=${PYTHON:-python3}; port=8950; log=/tmp/real-server.log
env "$@" $PY "$here/real.py" "$dir" $port "$REAL/testbot" "$REAL" >$log 2>&1 & pid=$!
trap 'kill $pid 2>/dev/null; wait $pid 2>/dev/null; rm -f $REAL/out*.bin' EXIT
for _ in $(seq 200); do
  curl -s -o /dev/null http://127.0.0.1:$port/ && break
  kill -0 $pid 2>/dev/null || { cat $log; exit 1; }; sleep 0.3
done
cpu() { awk '{print ($14+$15)/100}' /proc/$pid/stat; }
one() { # name mode [curl args]
  local name=$1 mode=$2; shift 2
  local c0=$(cpu) r
  r=$(curl -s -o $REAL/out.bin --max-time ${MAXTIME:-600} -w '%{http_code} %{size_download} %{time_total} %{time_starttransfer}' "$@" http://127.0.0.1:$port/dl/$name)
  local ok=CORRUPT; cmp -s $REAL/out.bin $REAL/f$name.bin && ok=intact
  echo "$r $c0 $(cpu)" | awk -v l="$label" -v n=$name -v m=$mode -v ok=$ok \
    '{printf "%-14s %4sMB %-8s http=%s %7.2f MB/s total=%6.2fs ttfb=%5.2fs cpu=%5.2fs %s\n", l, n, m, $1, $2/1048576/$3, $3, $4, $6-$5, ok}'
}
for name in ${FILES-2 50 300}; do one $name plain; done
users() { # label codes... : concurrent downloads, combined speed and integrity
  local what=$1; shift; local start=$(date +%s.%N) pids=() i=0 total=0 bad=0
  for c in "$@"; do i=$((i+1)); curl -s -o $REAL/out$i.bin --max-time 900 http://127.0.0.1:$port/dl/$c & pids+=($!); done
  wait "${pids[@]}"
  i=0; for c in "$@"; do i=$((i+1)); n=${c%%-*}; total=$((total+n)); cmp -s $REAL/out$i.bin $REAL/f$n.bin || bad=$((bad+1)); done
  awk -v a=$start -v b=$(date +%s.%N) -v l="$label" -v w="$what" -v t=$total -v bad=$bad 'BEGIN{printf "%-14s %s: %.2f MB/s combined, corrupt=%d\n", l, w, t/(b-a), bad}'
}
[ -n "${SAME:-}" ] && users "4 users, same 50MB file" 50-1 50-2 50-3 50-4
[ -n "${DIFF:-}" ] && users "2 users, different files" 50-1 300-1
if [ -n "${EXTRA:-}" ]; then
  one 50 browser --compressed -H 'Accept-Encoding: gzip'
  r=$(curl -s -o $REAL/out.bin -w '%{http_code} %{size_download} %{time_total} %{time_starttransfer}' -H 'Range: bytes=20000000-21999999' http://127.0.0.1:$port/dl/50)
  cmp -s $REAL/out.bin <(tail -c +20000001 $REAL/f50.bin | head -c 2000000) && ok=intact || ok=WRONG
  echo "$label seek 2MB: http/bytes/total/ttfb = $r $ok"
  curl -s -o $REAL/out.bin --max-time 2 http://127.0.0.1:$port/dl/300
  got=$(stat -c %s $REAL/out.bin)
  code=$(curl -s -C - -o $REAL/out.bin -w '%{http_code}' --max-time 600 http://127.0.0.1:$port/dl/300)
  cmp -s $REAL/out.bin $REAL/f300.bin && ok=intact || ok=CORRUPT
  echo "$label interrupted at $((got/1048576))MB, resume http=$code $ok"
fi
echo "$label peak RSS $(awk '/VmHWM/{print int($2/1024)}' /proc/$pid/status) MB"
grep -ciE "flood" $log | sed 's/^/flood-wait log lines: /'
