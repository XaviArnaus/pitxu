#!/bin/bash
HOST=pitxu.arnaus.net
while true; do
  GW=$(ip route | awk '/default/ {print $3; exit}')
  mem=$(free -m | awk '/Mem:/ {printf "mem_used=%s avail=%s ", $3, $7} /Swap:/ {printf "swap=%s", $3}')
  load=$(cut -d' ' -f1-3 /proc/loadavg)
  psi=$(head -1 /proc/pressure/memory 2>/dev/null)
  temp=$(vcgencmd measure_temp 2>/dev/null)
  thr=$(vcgencmd get_throttled 2>/dev/null)
  link=$(iw dev wlan0 link 2>&1 | tr '\n' ' ' | grep -oE "(Not connected|signal: [-0-9]+ dBm|tx bitrate: [0-9.]+ [A-Za-z/]+)" | tr '\n' ';')
  gw_ms=$(ping -c1 -W2 "$GW" 2>&1 | grep -oE "time=[0-9.]+" || echo "gw=FAIL")
  t0=$(date +%s.%N); getent hosts "$HOST" >/dev/null 2>&1 && ok=ok || ok=FAIL; t1=$(date +%s.%N)
  dns="dns=$ok $(echo "$t1 - $t0" | bc)s"
  logger -t blackbox "load=[$load] $mem psi=[$psi] $temp $thr link=[$link] $gw_ms $dns"
  sleep 5
done