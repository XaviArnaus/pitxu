## Outcome (2026-12-04): the cause was the router's 2.4 GHz setup, not the Zero

The Zero wouldn't join the home Wi-Fi after a boot, or got stuck after dropping, yet it joined a phone hotspot without trouble. Power saving, power supply and firmware were all fine, so the sections below were not the cause.

**Cause:** the FRITZ!Box 7590 AX had its 2.4 GHz band set to Wi-Fi 6 (802.11ax). That blocked the Wi-Fi 4 (802.11n) devices on 2.4 GHz. The Zero 2 W and the printer both failed, and nothing was registered on the router's 2.4 GHz. The FRITZ!Repeater 2400 (`74:42:7F:60:F9:DB`) was the only thing still serving 2.4 GHz, so the Zero only worked through it. The setting had been automatic until the channel was moved from 1 to 6 by hand. The router also self-updated that day (04:12). I couldn't confirm whether that update or the manual change set the standard to Wi-Fi 6.

**Fix:** set the 2.4 GHz Wi-Fi standard to Wi-Fi 4 (802.11n) in *Wi-Fi > Radio Channel* and restart the FRITZ!Box. The Zero then joined the router (`50:E6:36:A5:2E:1C`, channel 6) on its first attempt with the repeater unplugged. Wi-Fi 4 costs nothing on 2.4 GHz, since none of these devices can use Wi-Fi 6 there.

**How it was found, and what to look for next time**
- The router's BSSID never appeared in `nmcli dev wifi list`. The raw scan shows every BSS, one per line:
  ```bash
  sudo iw dev wlan0 scan | awk '/^BSS/{b=$2} /freq:/{f=$2} /signal:/{s=$2} /SSID:/{print b, f, s, $0}'
  ```
- `CTRL-EVENT-ASSOC-REJECT ... status_code=16` with `bssid=00:00:00:00:00:00` in the wpa_supplicant journal means the AP never answered. That is a timeout, not a wrong password or a security mismatch. Look at it with:
  ```bash
  journalctl -b -u wpa_supplicant --no-pager | grep -E "CTRL-EVENT|Trying to associate"
  ```
- The router's *System > Event Log > Wi-Fi* shows the Zero's MAC registering and deregistering. It's the quickest way to see which access point it was on and when the 2.4 GHz radio dropped everyone.
- Don't assume which BSSID is the router and which is the repeater. Confirm it in *Home Network > Mesh*. I got this wrong at first.
- Check whether other 2.4 GHz-only devices, such as a printer, work. If they don't, the problem is the router and not the Zero.

**Quirk seen through the repeater:** while the Zero was attached to the repeater (`74:42:7F:60:F9:DB`), the group key rotated every 20 minutes (at :16, :36 and :56 in the logs). The Zero's brcmfmac firmware fails to install the new key (`Failed to set GTK to the driver (alg=3 keylen=16 keyidx=1)` and `wsec_key error (-52)` in the journal), so wpa_supplicant disconnects and reconnects. It's harmless if the reconnect to the same BSSID takes about a second. The same GTK failure also happens directly on the router (`50:E6:36:A5:2E:1C`), for example at 12:29:43 with key index 2, and the reconnect took about 2 seconds, so it isn't specific to the repeater. A separate outage of about 28 seconds also occurred on the router (12:35:58 disconnect with `reason=0`, four `status_code=16` timeouts, reconnect at 12:36:26). It recovered by itself, and its cause is still open. Check it with:

```bash
journalctl -b --no-pager | grep -E "Failed to set GTK|CTRL-EVENT-(DISCONNECTED|CONNECTED|ASSOC-REJECT)" | tail -20
```

When the repeater is plugged back in, re-check whether the Zero ends up on it and whether the 20-minute reconnects return and get stuck. Only then add the watchdog in section 7.

**Second finding: the router's 2.4 GHz channel hops.** At 12:36 the router logged `A very strong source of interference was detected on channel 4 (2.427 GHz); channel switched automatically`. Every 2.4 GHz device (the Zero, a printer and a PC) dropped and rejoined within about 30 seconds. The Zero's `tx_failed` counter and bitrate had been degrading for a minute before that. The router had been running 40 MHz with primary channel 4, which `nmcli` shows as channel 6 (the centre of the 40 MHz block), and it switched to channel 1 at 20 MHz. A manual channel setting didn't prevent this, so the plan is to leave the 2.4 GHz channel on automatic, keep the Wi-Fi 4 standard, and not pin a channel on the Zero. Expect an occasional outage of about 30 seconds when the router hops. Check the router's current channel from the Zero with:

```bash
iw dev wlan0 info | grep -E "channel|width"
```

A repeater can't follow a root channel that keeps changing, which is probably why the repeater lost sync.

---

Everything below is the generic checklist I wrote before the cause was found. Keep it for other Zero Wi-Fi problems.

I can't run any of this on the Zero, so these are the checks and fixes I'd do, in order. The first two sections give the best chance of finding the cause. Run the checks in section 4 right after the next loss, before you reset it.

## 1. Make the evidence survive a hard reset

A reset wipes a volatile journal, so you can't see what happened before it.

```bash
sudo mkdir -p /var/log/journal
sudo sed -i 's/^#\?Storage=.*/Storage=persistent/' /etc/systemd/journald.conf
sudo systemctl restart systemd-journald
```

After the next loss and reset, read the previous boot with `journalctl -b -1 -p warning --no-pager | tail -150`.

## 2. Power supply check (my top suspect)

A Zero 2 W on a PiSugar battery that sags under load can drop the Wi-Fi chip without any software cause.

```bash
vcgencmd get_throttled              # 0x0 is healthy
dmesg -T | grep -i -E "volt|throttl"
vcgencmd measure_volts core
vcgencmd measure_temp
```

These are the `get_throttled` bits:
- `0x1`: under-voltage now.
- `0x4`: throttled now.
- `0x10000`: under-voltage has occurred since boot.
- `0x40000`: throttling has occurred since boot.

Any non-zero value means power is a problem. Then check the PiSugar side:

```bash
systemctl status pisugar-server
echo "get battery" | nc -q 0 127.0.0.1 8423
echo "get battery_charging" | nc -q 0 127.0.0.1 8423
```

The PiSugar web UI on port 8421 shows its auto-shutdown and schedule settings. Make sure no auto power-off, low-battery cutoff or timed sleep is enabled.

## 3. Wi-Fi power save and roaming

Check the current state:

```bash
iw dev wlan0 get power_save
cat /sys/class/net/wlan0/device/power/control    # "auto" means runtime power management is on
nmcli -f 802-11-wireless.powersave con show "CATALUNYA_LLIURE"
iw reg get
```

Disable it now (this is lost on reboot):

```bash
sudo iw dev wlan0 set power_save off
echo on | sudo tee /sys/class/net/wlan0/device/power/control
```

Make it permanent through NetworkManager (value 2 means off):

```bash
sudo tee /etc/NetworkManager/conf.d/wifi-powersave-off.conf <<'EOF'
[connection]
wifi.powersave = 2
EOF
nmcli con mod "CATALUNYA_LLIURE" 802-11-wireless.powersave 2
nmcli con mod "<your hotspot name>" 802-11-wireless.powersave 2
```

The next commands stop the Zero from drifting to the hotspot and from missing the router:

```bash
# The home network wins over the hotspot, and it retries forever
nmcli con mod "CATALUNYA_LLIURE" connection.autoconnect-priority 100 connection.autoconnect-retries 0
nmcli con mod "<hotspot>" connection.autoconnect-priority 0
# Use the real MAC (MAC randomisation can upset routers).
# Don't pin the band or channel while the router uses automatic channel selection: after a
# channel switch the Zero would keep looking on the old channel.
nmcli con mod "CATALUNYA_LLIURE" \
    802-11-wireless.cloned-mac-address permanent 802-11-wireless.mac-address-randomization never
sudo nmcli con up "CATALUNYA_LLIURE"
sudo raspi-config nonint do_wifi_country DE      # or your real country code
```

Known fix for Pi disconnects on the brcmfmac driver (reboot after):

```bash
echo "options brcmfmac roamoff=1 feature_disable=0x82000" | sudo tee /etc/modprobe.d/brcmfmac.conf
```

## 4. Right after the next loss, before resetting

If you can still reach it, or from the persistent journal:

```bash
iw dev wlan0 link
iw dev wlan0 station dump         # check signal, "beacon loss", "tx failed" and "tx retries"
nmcli dev status; nmcli dev wifi list --rescan yes
journalctl -u NetworkManager -u wpa_supplicant --since "-30min" --no-pager | tail -80
journalctl -k --since "-30min" | grep -i -E "brcm|wlan|sdio|oom|killed|volt"
free -m; cat /proc/pressure/memory; uptime
```

If `/proc/pressure/memory` shows large `some avg10` values, the Zero is thrashing on swap. In that state it can't answer SSH or Wi-Fi keepalives even though the radio is fine.

## 5. Other power and sleep mechanisms

```bash
cat /sys/devices/system/cpu/cpu0/cpufreq/scaling_governor
vcgencmd measure_clock arm
systemctl status sleep.target suspend.target
sudo systemctl mask sleep.target suspend.target hibernate.target hybrid-sleep.target
loginctl show-session $(loginctl | awk 'NR==2{print $1}') | grep -i idle
```

The Zero doesn't really suspend, so these are only for completeness.

To force the CPU to full speed while testing:

```bash
echo performance | sudo tee /sys/devices/system/cpu/cpu*/cpufreq/scaling_governor
```

The Wi-Fi and Bluetooth chip is shared, so Bluetooth can degrade Wi-Fi. If you don't use Bluetooth, disable it:

```bash
sudo systemctl disable --now bluetooth hciuart
# or in /boot/firmware/config.txt:  dtoverlay=disable-bt
```

## 6. Log everything every 10 s to find the pattern

Start it in `tmux` or with `nohup`. After a loss, the last lines show what changed first.

```bash
nohup bash -c 'while true; do echo "$(date +%T) $(iw dev wlan0 link | grep -E "SSID|signal" | tr "\n" " ") thr=$(vcgencmd get_throttled) load=$(cut -d" " -f1 /proc/loadavg) avail=$(free -m | awk "/Mem/{print \$7}")MB" >> ~/health.log; sleep 10; done' >/dev/null 2>&1 &
```

Please send me `~/health.log` and the previous-boot journal after the next loss.

## 7. If it stays unreachable even with all of the above

A watchdog brings the Wi-Fi back when the gateway doesn't answer. It's `bin/wifi-reconnect.sh`, run as a service like the blackbox. It never reboots the device.

```bash
bin/pitxu link_wifi_reconnect     # links the service, then enables and starts it
bin/pitxu wifi_reconnect          # what it did (previous boot by default, or: current, follow)
```

It pings the gateway every 15 s. After 60 s of failure it rescans and asks NetworkManager to connect, after 3 minutes it restarts `wpa_supplicant` and NetworkManager, and after 6 minutes it reloads the `brcmfmac` driver. If it still fails, a new round starts after another 6 minutes. A router channel switch (about 30 s) does nothing. The times are settings at the top of the script, and `WIFI_RECONNECT_DRY_RUN=1` shows what it would do without doing it.