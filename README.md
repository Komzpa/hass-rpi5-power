# Raspberry Pi Power

[![HACS Custom](https://img.shields.io/badge/HACS-custom-41BDF5.svg)](https://hacs.xyz)

Home Assistant sensors for Raspberry Pi power and throttling telemetry: the
firmware's throttle flags, the kernel's undervoltage counter, and, on boards
that expose them, the PMIC's thirteen voltages and twelve currents.

If your Pi randomly freezes, throttles, or drops USB devices under load, this
tells you whether the supply is the reason — with numbers, not guesses.

## Modes

| Board family | What the integration exposes |
| --- | --- |
| Boards whose firmware exposes `pmic_read_adc` | Rail voltages and currents, input-voltage min/max/mean, board power, throttle flags, temperature, undervoltage counter |
| Other Raspberry Pi models with `get_throttled` | Throttle flags, SoC temperature, undervoltage counter |

The full rail view is the original Pi 5 target. Older boards still have useful
firmware telemetry even though they have no metered PMIC rails.

## Why this exists

The Pi 5's rails are not in sysfs. `rpi_volt` exposes a single
`in0_lcrit_alarm` boolean; `rp1_adc` is a different ADC on a different chip. The
measurements themselves only exist inside the VideoCore firmware, and the only
thing that normally asks for them is `vcgencmd`.

Home Assistant Core runs in a container that has `/dev/vcio` — and no `vcgencmd`,
with no supported way to add one. So the usual answers do not work:

| Approach | Why it does not work |
| --- | --- |
| `command_line` sensor calling `vcgencmd` | The binary is not in the Core container and cannot be installed there |
| SSH from another machine | A privileged container per poll; one sample a minute at best, which misses every dip |
| An add-on publishing over MQTT | Works, but needs a broker, and the entities belong to MQTT rather than to the board |

This integration talks to the firmware mailbox itself, in pure Python. No
dependencies, no broker, no shelling out.

## What you get

One device, `Raspberry Pi power`, with:

| Entity | Notes |
| --- | --- |
| Input voltage | Last sample of the 5 V input, on boards with PMIC rails |
| Input voltage minimum | **The useful one.** Lowest sample in the update window, on boards with PMIC rails |
| Input voltage maximum / mean | Disabled by default |
| Board power | Sum of volts × amps over the metered rails, input and RTC cell excluded |
| Undervoltage events | Counted from the kernel log, `total_increasing` |
| Undervoltage / Throttled | Live flags from `get_throttled` |
| Undervoltage / Throttled since boot | Latched by the firmware, cleared only by a reboot |
| ARM frequency capped, Soft temperature limit | Both halves, disabled by default |
| 25 per-rail voltage and current sensors | On boards that expose them; `VDD_CORE`, `3V3_SYS`, `1V1_SYS`, `0V8_SW` enabled; the rest disabled |
| SoC temperature, Samples per window, Throttle flags, Last boot | Diagnostic, disabled by default |

| Supply source resistance | **The headline number.** How far the rail falls per amp drawn |
| Supply open-circuit voltage | What the supply actually produces unloaded — often not the 5.0 V on the label |
| Input current (estimated) | Metered rails referred back to the input |
| Voltage lost in the supply path | Open-circuit minus what the board sees, right now. Disabled by default |

### Sampling

A brownout on a Pi lasts milliseconds. Poll once a minute and the rail reads a
comfortable 4.8 V in every single sample while the kernel logs a dozen
`Undervoltage detected!` lines in between.

So the integration samples the rail every 2 seconds and publishes every 30
(both configurable), and what it publishes is the **minimum over the window**
rather than a spot check. One read costs about 25 ms, so this is cheap.

The counter of kernel undervoltage reports is the ground truth: the kernel sees
every dip, and no sampler ever will. If that number climbs, the supply is
inadequate even when every voltage sensor looks fine.

It counts what the kernel ring buffer still holds when Home Assistant starts,
plus everything after that — not strictly "since boot", because a board that
reports often enough will have wrapped the ring and lost the oldest records. The
absolute number is not the signal; the slope is.

### Is it the supply, or is it the wiring?

A Pi that browns out is almost always diagnosed by current: is the supply really
delivering its rated amps, is the NVMe drawing more than expected. That framing
hides the more common fault, because what matters is not how many amps the
supply *can* produce but **how far the rail falls per amp actually drawn**.

The board is its own load and it varies constantly, so no special equipment is
needed. Sample the input voltage and the current at the same instant, often
enough, and the pairs land on a line:

```
V = V_oc − R × I
```

The intercept is the supply's real setpoint. The gradient is the series
resistance of everything between the regulator and the board. The integration
fits both continuously over a rolling 15-minute window and publishes them as
sensors, so the diagnosis reads directly off the dashboard:

* **High resistance, sane open-circuit voltage** — the supply is fine and the
  path is not. Look at the leads, the connector, or a converter without remote
  sense. A bigger supply makes this *worse*, not better: it lets the board pull
  more current through the same resistance.
* **Low resistance, low open-circuit voltage** — the wiring is fine and the
  supply is set too low. Trim it up if you can.
* **Both bad** — start with the wiring; you cannot judge a supply through a
  lossy path.

The measurement that motivated this read **300 mΩ**, which is 0.3 V lost per
amp. At 5 A that path alone would drop 1.5 V and leave 3.5 V at the board — so
no supply rated in amps could have fixed it, and the months spent looking for a
better one were spent on the wrong axis.

Two honesty notes, both visible as attributes on the sensor:

* The PMIC does not meter the 5 V input, so the current is derived from the
  rails it does meter. Loads it cannot see — USB, the HAT header, an NVMe — are
  missing, making the absolute current a lower bound. The **fit does not care**:
  a constant hidden load shifts every point equally along the current axis,
  which moves the intercept and leaves the gradient alone. That is exactly what
  `test_a_constant_unmetered_load_moves_the_intercept_not_the_gradient` pins.
* `r_squared` is the trust signal. A window where the machine sat still has no
  gradient to offer, so the sensor reports nothing at all rather than inventing
  one — the fit is refused below 0.15 A of spread or 30 points.

If the machine is too idle to produce spread on its own, call the
`rpi5_power.measure_source_resistance` action. It walks the CPU up through a few
load levels, measures at each, and returns the fit — including
`voltage_at_5a`, the number that ends the argument. It pegs the cores for about
half a minute, which is why it is a manual action and not a schedule.

If the action cannot fit a model, its `reason` explains which condition failed.
Enough samples and current variation are not sufficient when reported voltage
stays flat or rises with load. See the [measured example and regression data](docs/supply-model-voltage-rise.md).

## Installing

### HACS

1. HACS → three-dot menu → **Custom repositories**
2. Repository `https://github.com/Komzpa/hass-rpi5-power`, type **Integration**
3. Install, restart Home Assistant
4. **Settings → Devices & services → Add integration → Raspberry Pi 5 Power**

### Manually

Copy `custom_components/rpi5_power` into your `config/custom_components/`,
restart, then add the integration.

## Other Pis in the house

The integration reads the board Home Assistant itself runs on. For every other
Pi, `agent/rpi_power_agent.py` reports the same telemetry from wherever it is.
It reuses the same four modules the integration uses, so both halves stay one
implementation, and it publishes MQTT discovery — the entities look and behave
like the integration's, on their own device page.

It needs no packages outside the standard library, and no broker credentials:
it calls Home Assistant's `mqtt.publish` service with a long-lived token, which
is narrower than an MQTT user account and revocable on its own.

```bash
sudo mkdir -p /opt/rpi-power-agent
sudo cp agent/rpi_power_agent.py \
        custom_components/rpi5_power/{mailbox,kmsg,resistance,const}.py \
        /opt/rpi-power-agent/

printf 'HA_URL=http://homeassistant.local:8123\nHA_TOKEN=%s\n' "$TOKEN" \
  | sudo tee /etc/rpi-power-agent.env >/dev/null
sudo chmod 0600 /etc/rpi-power-agent.env

sudo install -m 0644 agent/rpi-power-agent.service /etc/systemd/system/
sudo systemctl enable --now rpi-power-agent
```

Entity ids are `sensor.<node>_power_*`, where `<node>` defaults to the hostname
and can be set with `--node`. Try it before installing the unit:

```bash
HA_URL=... HA_TOKEN=... python3 agent/rpi_power_agent.py --once -v
```

A service call carries no last will, so the agent going away is detected from
the Home Assistant side: every entity is published with `expire_after`, and goes
unavailable four missed cycles after the agent stops. State is deliberately
published unretained, so a restart cannot bring back an old reading looking
current.

The MQTT integration must be configured in Home Assistant, since that is what
provides `mqtt.publish` and consumes the discovery topics.

## Requirements

* A Raspberry Pi with firmware support for `get_throttled`.
* PMIC rail entities require firmware support for `pmic_read_adc`.
* Read/write access to `/dev/vcio` from wherever Home Assistant runs:

| Install method | Status |
| --- | --- |
| Home Assistant OS | Works as-is |
| Home Assistant Supervised | Works as-is |
| Home Assistant Container | Add `--device /dev/vcio --device /dev/kmsg` |
| Home Assistant Core (venv) | Add the user to the `video` group |

`/dev/kmsg` is optional and only powers the undervoltage counter; without it,
every other entity still works.

## The protocol, for anyone doing this again

The mailbox call is the "get gencmd result" property tag, `0x00030080`. Its
buffer layout has one trap in it:

```
word 0  total size of this message, in bytes
word 1  0 on request, 0x80000000 on a successful response
word 2  0x00030080
word 3  size of the value buffer
word 4  request size
word 5  error response   <-- inside the value buffer, before the string
word 6  the command string starts HERE, NUL-terminated
...
last    0, the end tag
```

Word 5 is the trap. Put the command where every other property tag puts its
payload — at the start of the value buffer — and the firmware reads it four
bytes in. `measure_temp` arrives as `re_temp`, and the reply is a completely
believable `error=1 error_msg="Command not registered"`, which reads like *this
firmware does not support that command* rather than *you framed it wrong*. It
cost an afternoon and a detour into building an add-on instead.

`vcgencmd` uses a 1024-byte value buffer. A full `pmic_read_adc` reply is 909
bytes, close enough to the edge that one more rail in a future firmware would
truncate silently, so this uses 4096.

## Licence

MIT.
