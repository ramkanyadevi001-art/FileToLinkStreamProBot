#!/usr/bin/env bash
# Before/after benchmark on a SIMULATED Telegram. Usage: bench/run.sh [git-ref-to-compare]
set -u
cd "$(dirname "$0")/.."
PY=${PYTHON:-python3}
rm -rf /tmp/bench-old && git worktree add -q --detach /tmp/bench-old "${1:-origin/main}"
trap 'kill $(jobs -p) 2>/dev/null; git worktree remove --force /tmp/bench-old' EXIT

cpu() { awk '{print ($14+$15)/100}' /proc/$1/stat; }
get() { curl -s -o "$2" --max-time 120 -w '%{size_download} %{time_total} %{http_code} %{time_starttransfer}' "${@:3}" "$1"; }

for rtt in 170 15; do
  port=8900
  for dir in /tmp/bench-old "$PWD"; do
    port=$((port + 1)); label=$([ "$dir" = "$PWD" ] && echo after || echo before)
    RTT_MS=$rtt $PY bench/server.py "$dir" $port >/tmp/bench-$port.log 2>&1 & pid=$!
    until curl -s -o /dev/null http://127.0.0.1:$port/; do
      kill -0 $pid 2>/dev/null || { cat /tmp/bench-$port.log; exit 1; }; sleep 0.3
    done
    want=$(cat /tmp/bench-$port.sha); url=http://127.0.0.1:$port/dl/a
    echo "== $label, Telegram round trip ${rtt}ms"
    for mode in plain browser; do
      opts=(); [ $mode = browser ] && opts=(--compressed -H 'Accept-Encoding: gzip')
      c0=$(cpu $pid)
      read -r size secs code ttfb < <(get $url /tmp/bench.bin ${opts[@]+"${opts[@]}"})
      got=$(sha256sum /tmp/bench.bin | cut -d' ' -f1)
      awk -v s=$size -v t=$secs -v c0=$c0 -v c1=$(cpu $pid) -v m=$mode -v ok=$([ $got = $want ] && echo ok || echo CORRUPT) \
        'BEGIN{printf "  %-8s %6.1f MB/s (file)  cpu %.2fs  sha256 %s\n", m, 64/t, c1-c0, ok}'
    done
    read -r size secs code ttfb < <(get $url /tmp/bench.bin -H 'Range: bytes=10000000-11999999')
    echo "  seek 2MB range: http=$code bytes=$size first_byte=${ttfb}s total=${secs}s"
    start=$(date +%s.%N)
    pids=()
    for i in 1 2 3 4; do get http://127.0.0.1:$port/dl/u$i /tmp/bench$i.bin >/dev/null & pids+=($!); done
    wait "${pids[@]}"
    bad=0; for i in 1 2 3 4; do [ "$(sha256sum /tmp/bench$i.bin | cut -d' ' -f1)" = "$want" ] || bad=$((bad+1)); done
    awk -v a=$start -v b=$(date +%s.%N) -v bad=$bad 'BEGIN{printf "  4 users, 4 files: %.1f MB/s combined, corrupt=%d\n", 256/(b-a), bad}'
    echo "  server peak RSS: $(awk '/VmHWM/{print int($2/1024)}' /proc/$pid/status) MB (includes the 64 MB fake file)"
    kill $pid; wait $pid 2>/dev/null
  done
done
rm -f /tmp/bench*.bin
