#!/bin/bash
# Wi-Fi watchdog: when the Wi-Fi stops working, it brings it back by itself, from the gentlest step to the harshest.
#   A Zero that lost its Wi-Fi cannot be reached to fix it, and its Wi-Fi chip can get stuck after the router changes channel
#   (see docs/anti-power-saving-rpi-zero.md). It never reboots the device, on purpose.
# It runs as a service (config/system/wifi-reconnect.service, `pitxu link_wifi_reconnect`) and it is read with `pitxu wifi_reconnect`.
#
# Every INTERVAL seconds it pings the default gateway of the Wi-Fi interface, not the internet: an internet failure is not a Wi-Fi
# failure. No default route is a failure too. While it keeps failing, it goes up one step at a time, each step once per round:
#   1. after RESCAN_AFTER s   rescan the networks and ask NetworkManager to connect (refreshes the channels the supplicant knows)
#   2. after RESTART_AFTER s  restart wpa_supplicant and NetworkManager
#   3. after DRIVER_AFTER s   reload the Wi-Fi driver (brcmfmac) and restart NetworkManager
# If it still fails after another DRIVER_AFTER s, a new round starts. A short outage does nothing (the router changing its channel
# takes about 30 s). Only the changes are logged, so the journal stays quiet while the Wi-Fi works.
#
# WIFI_RECONNECT_IFACE          the Wi-Fi interface (default: wlan0)
# WIFI_RECONNECT_INTERVAL       seconds between checks (default: 15)
# WIFI_RECONNECT_RESCAN_AFTER   seconds of failure before step 1 (default: 60)
# WIFI_RECONNECT_RESTART_AFTER  seconds of failure before step 2 (default: 180)
# WIFI_RECONNECT_DRIVER_AFTER   seconds of failure before step 3 (default: 360)
# WIFI_RECONNECT_DRY_RUN        1 logs what it would do without doing it (it does not need root)

IFACE="${WIFI_RECONNECT_IFACE:-wlan0}"
INTERVAL="${WIFI_RECONNECT_INTERVAL:-15}"
RESCAN_AFTER="${WIFI_RECONNECT_RESCAN_AFTER:-60}"
RESTART_AFTER="${WIFI_RECONNECT_RESTART_AFTER:-180}"
DRIVER_AFTER="${WIFI_RECONNECT_DRIVER_AFTER:-360}"
DRY_RUN="${WIFI_RECONNECT_DRY_RUN:-0}"

if [ "$DRY_RUN" != "1" ] && [ "$(id -u)" -ne 0 ]; then
  echo "It needs root (it runs as a service): sudo $0" >&2
  exit 1
fi

# One line in the journal, readable with `journalctl -t wifi-reconnect`, and on the screen if there is one
log() {
  logger -t wifi-reconnect "$1"
  [ -t 1 ] && echo "$1"
}

# Run a command with a time limit, so a stuck step cannot stop the watchdog. A failure is logged and does not stop the steps.
act() {
  if [ "$DRY_RUN" = "1" ]; then
    log "  (dry run) $*"
    return 0
  fi
  timeout 60 "$@" >/dev/null 2>&1
  local rc=$?
  [ "$rc" -ne 0 ] && log "  '$*' failed ($rc)"
  return 0
}

pause() {
  [ "$DRY_RUN" = "1" ] || sleep "$1"
}

# Does the gateway of the Wi-Fi answer?
gateway_answers() {
  local gw
  gw=$(ip route show default dev "$IFACE" 2>/dev/null | awk '{print $3; exit}')
  [ -n "$gw" ] && ping -c 1 -W 2 -I "$IFACE" "$gw" >/dev/null 2>&1
}

step_rescan() {
  log "Step 1: rescan and connect"
  act nmcli dev wifi rescan ifname "$IFACE"
  pause 8
  act nmcli dev connect "$IFACE"
}

step_restart() {
  log "Step 2: restart wpa_supplicant and NetworkManager"
  act systemctl restart wpa_supplicant
  act systemctl restart NetworkManager
}

step_driver() {
  log "Step 3: reload the Wi-Fi driver"
  act rfkill unblock wifi
  local wcc=0
  # brcmfmac_wcc exists only in the newer kernels
  if lsmod | grep -q '^brcmfmac_wcc'; then
    wcc=1
    act modprobe -r brcmfmac_wcc
  fi
  act modprobe -r brcmfmac
  pause 2
  act modprobe brcmfmac
  [ "$wcc" -eq 1 ] && act modprobe brcmfmac_wcc
  pause 5
  act systemctl restart NetworkManager
}

outage_started=-1   # the second ($SECONDS) the outage started, -1 while the Wi-Fi works
round_started=0     # the second the current round of steps started
step=0              # the last step done in this round

while true; do
  if gateway_answers; then
    if [ "$outage_started" -ge 0 ]; then
      log "The gateway answers again after $((SECONDS - outage_started)) s"
    fi
    outage_started=-1
    step=0
  else
    if [ "$outage_started" -lt 0 ]; then
      outage_started=$SECONDS
      round_started=$SECONDS
      step=0
      log "The gateway does not answer"
    fi
    elapsed=$((SECONDS - round_started))
    if [ "$step" -lt 1 ] && [ "$elapsed" -ge "$RESCAN_AFTER" ]; then
      step=1
      step_rescan
    elif [ "$step" -lt 2 ] && [ "$elapsed" -ge "$RESTART_AFTER" ]; then
      step=2
      step_restart
    elif [ "$step" -lt 3 ] && [ "$elapsed" -ge "$DRIVER_AFTER" ]; then
      step=3
      step_driver
    elif [ "$step" -eq 3 ] && [ "$elapsed" -ge $((DRIVER_AFTER * 2)) ]; then
      log "Still failing after $((SECONDS - outage_started)) s: a new round starts"
      round_started=$SECONDS
      step=0
    fi
  fi
  sleep "$INTERVAL"
done
