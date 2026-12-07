# Status LED (Client)

The RGB LED of the Whisplay HAT shows what the Client is doing. Only the Client uses it.

| State | Look | When |
|---|---|---|
| error | red, blinking | an error event in the last `gpio.leds.error_seconds` (Xprocess action failure, Painter loop failure, monitor pass failure) |
| connection | blue, blinking | `SHARED_CONNECTION_FAILURES` > 0 |
| starting | configurable | the application is starting |
| restarting | configurable | waiting for Main to restart (language change) |
| chatbot | green, blinking | chatbot busy |
| network | green, still | network busy (set `mode: blink` to follow it) |
| ok | green, still | idle (or `off` with `gpio.leds.off_when_idle`) |

Priority: error > connection > starting > restarting > chatbot > network > ok. Colours and modes are in `gpio.leds.states` (`config/gpio.yaml.dist`).

## Enable it (on the Zero)

```yaml
gpio:
  mock: False
  leds:
    enabled: True
    mock: False
```

Hardware check: `bin/led_test` (gpiozero) or `bin/led_test --pinctrl`.

## systemd

`config/system/pitxu.service` calls `bin/pitxu-led`, as root (`+`), for what happens outside the application:

- `ExecStartPre`: paints the boot colour (magenta by default, `PITXU_LED_BOOT_COLOR`) until the app takes over.
- `ExecStopPost`: off on a normal stop, red if `$SERVICE_RESULT` is not `success` (crash, signal, timeout).
- `RestartSec=5` keeps the red visible between crash restarts.

The pins in `bin/pitxu-led` (`PITXU_LED_*_PIN`, default 25/24/23) must match `gpio.leds.pins`. After editing the unit: `sudo cp ... /etc/systemd/system/ && sudo systemctl daemon-reload`.
