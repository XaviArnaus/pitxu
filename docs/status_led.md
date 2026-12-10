# Status LED (Client)

The RGB LED of the Whisplay HAT shows what the Client is doing. Only the Client uses it.

| State | Look | When |
|---|---|---|
| closing_failed | red, blinking | a step of the closing failed (the application goes on closing and leaves with exit code 2) |
| closing | magenta, blinking | the application is closing (from the first thing it does until the last) |
| error | red, blinking | an error event in the last `gpio.leds.error_seconds` (Xprocess action failure, Painter loop failure, monitor pass failure) |
| connection | blue, blinking | `SHARED_CONNECTION_FAILURES` > 0 |
| starting | magenta, blinking | the application is starting |
| restarting | magenta, blinking | waiting for Main to restart (language change) |
| chatbot | green, blinking | chatbot busy |
| network | green, still | network busy (set `mode: blink` to follow it) |
| ok | green, still | idle (or `off` with `gpio.leds.off_when_idle`) |

Priority: closing_failed > closing > error > connection > starting > restarting > chatbot > network > ok. Colours and modes are in `gpio.leds.states` (`config/gpio.yaml.dist`).

## Closing

Magenta is for starting and closing. `close_nicely` sets `closing` as the first thing it does and releases the LED as the very last step, so a closing that gets stuck is a LED that keeps blinking in magenta: systemd ends it after `TimeoutStopSec` (120 s) and paints red (`bin/pitxu-led stop`).

A closing step that fails (they are logged and the next ones still run) turns the LED red and blinking, leaves it like that (it is not turned off) and the application exits with code 2. `SuccessExitStatus` only has 1, so systemd sees a failed stop and paints red for the `RestartSec` window. The exits that ask for a shutdown, a reboot or a restart (`avoid_final_exit`) do not exit from there, but the LED is also left red if a step failed.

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
