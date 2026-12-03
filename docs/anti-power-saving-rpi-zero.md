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
# Pin the band and channel, and use the real MAC (MAC randomisation can upset routers)
nmcli con mod "CATALUNYA_LLIURE" 802-11-wireless.band bg 802-11-wireless.channel 6 \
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

Run a small watchdog that bounces Wi-Fi when the gateway doesn't answer. It's a workaround, so use it after the cause is found. I can write it as a systemd timer if you want.