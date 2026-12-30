# cdale: how the house runs on-grid and off-grid

This folder holds the ESPHome nodes and Home Assistant packages for one house: Midea heat pumps
driven over IR with Follow Me, CYD wall panels, a resistive water heater, an EG4 18kPV inverter with
a 28.6 kWh battery, and solar. The house is either **on-grid** (normal) or **off-grid** (an outage, on
battery and solar), and either **occupied** or **vacant** (`input_boolean.house_awake`).

**Home Assistant decides; the nodes execute; each node has a simple fallback if HA disappears.** Every
decision is written to an append-only log, so a season can be replayed and the thresholds tuned.

The owner's deployment checklist is [`HUMAN_TASKS.md`](HUMAN_TASKS.md).

Shared with the other houses, from [`../common/ha/packages/`](../common/ha/packages/): `panel_notify.yaml` (`script.house_notify`:
the phones and Pushover, where configured; the CYD panels' message queue and the Andon lights for a message
that asks for an Andon colour, while the house is awake; any panel or phone answers for everyone); and the alerts that use it: `problem.yaml` (any
`device_class: problem` sensor), `smoke.yaml` (any `device_class: smoke` sensor, urgent, Andon red) and `zigbee.yaml`
(devices offline, critical outlets off). A sensor with its own alert sets `own_alert: true` so `problem.yaml` skips it.

## Packages (`ha/packages/`)

| file | what it does |
|---|---|
| `power.yaml` | grid import/export power and energy (existing) |
| `hvac_cop.yaml` | heat-pump COP/BTU estimates (while the unit is requested HEAT: `binary_sensor.heat_pump_<unit>_heating`), defrost detection |
| `offgrid_core.yaml` | the off-grid gate (read from the inverter), the off-grid load shed, the solar window, the spare-solar estimate |
| `water_heater_model.yaml` | the hot water left in the tank, in gallons and showers |
| `water_heater_control.yaml` | the off-grid hot-water share, the on-grid 4-9 PM block, and the one switch decision |
| `hvac_settings.yaml` | each zone's target T and its on/off switch |
| `hvac_control.yaml` | HEAT / COOL per area, setpoints per zone, the off-grid ladders, apply and reassert |
| `hvac_probes.yaml` | the room temperature per zone (`sensor.temp_<zone>`, and the IR nodes' Follow Me feed `sensor.hvac_temp_<zone>`): the mean of its probes, with stale, stuck and outlying probes dropped |
| `hvac_watchdog.yaml` | alerts when a unit's real mode (UART, or XYE for the bedrooms) disagrees with what HA sent (IR) |
| `alerts.yaml` | Pushover alerts for states that need a person (below) |
| `cdale_log.yaml` | the decision log, the 10-minute snapshot, boot/reload records, the startup pass |
| `cdale_halt.yaml` | the manual halt switches: controls, temperatures, Follow Me tweaks, experiments (below) |

Every controller follows one pattern. **A trigger-based template sensor decides**, with the decision and
its reasons in attributes (`rule`, `why`). **A dumb automation applies it**, only when the desired
state differs from the actual one, and calls `script.cdale_log`. IR is sent on change only, never on
a timer (each frame makes the unit beep). The decision templates are tested with plain jinja2:

    python3 -I cdale/ha/packages/tests/run_all.py

**After a restart nothing is remembered.** On every HA start (`cdale_startup`) each area's mode is picked
afresh, the off-grid ladders start at rung 0 and the water-heater credit at 0. The pass then waits for
the grid state (the gate restores its last value across the restart, but is unavailable until the
inverter, or the Emporia, reports again, usually seconds; up to 15 min), and sweeps: zone targets back to 70 °F, zone switches on (the A-frame and
basement off while off-grid), then every zone and the water heater applied from the fresh decisions for
that grid state and occupancy. If the grid is still unknown after 15 min, it sweeps anyway and again as
soon as the grid is known. The hot-water estimate is a tank model, not control state, so it keeps
its value.

## Zones, areas and modes

Six zones, each with its own target T (`input_number.hvac_target_<zone>`, default 70 °F) and switch
(`input_boolean.hvac_power_<zone>`). A multi-zone outdoor unit can only heat or cool at one time, so
**the mode is decided per area** (per outdoor unit), and the setpoints per zone:

| area | zones |
|---|---|
| `family` | `upstairs_loft`, `downstairs_kitchen` |
| `bedrooms` | `upstairs_bedrooms`, `downstairs_bedrooms` (ducted handlers) |
| `a_frame` | `a_frame` |
| `basement` | `basement` |

HA picks HEAT or COOL (not Midea AUTO). An area *enters* a mode when its temperature crosses a
trigger and *stays* in it, the unit holding its setpoint, until the opposite trigger is crossed.
Switching needs the opposite trigger held 30 min and at least 2 h since the last switch.
Between the triggers with no remembered mode (after a restart), it starts in HEAT if it's colder
outdoors than indoors, else COOL.

| grid | occupancy | units | enter HEAT below | HEAT setpoint | enter COOL above | COOL setpoint |
|---|---|---|---|---|---|---|
| on-grid | occupied | all six | T − 2 | T − 2 | T + 4 | T + 4 |
| on-grid | vacant | house (not the A-frame, basement) | 55 °F | 55 °F | never | – |
| off-grid | occupied | house | 70 °F | 72 °F | 74 °F | 71 °F |
| off-grid | vacant | house | 68 °F | 72 °F | never | – |

- The area's temperature is the mean over its switched-on zones (on-grid occupied: the mean of
  room − T).
- A switched-off zone is sent `off` and left out.
- The A-frame and basement run only on-grid and occupied, and the off-grid load shed's second stage
  turns them off.
- **Off-grid, the units run only inside the solar window**; outside it they're off and the mode is
  remembered. A propane boiler at 40 °F (by hand, no HA control) is the freeze backstop for every room but the
  A-frame, which isn't on it.

**Demand lift (on-grid heating, kitchen/loft and bedrooms).** Midea's manual calls what a head asks for its
*capacity demand*: a code for its band of room minus setpoint, times its size. Measured in the cold, that
demand tapers off while the room is still about 3-5 °C below the setpoint, so the house stalls short with
the outdoor units at half power. The lift works like a furnace's second stage (W2):
- **Up:** a room at least 1 °F below its setpoint that hasn't gained 0.5 °F in 30 min is reported 1 °C colder
  than it is (Follow Me, so no beep and the same setpoint), up to 4 °C. A defrost restarts the wait.
- **Down:** within 0.5 °F of the setpoint, 1 °C less every 10 min; none at once if it's 1 °F over.
- **Never** off-grid (only the ladder's demand caps apply there), in COOL, without a room reading, or while
  automated controls are halted. If HA is lost it ends with Follow Me, after 10 min.
- **On by default;** `input_boolean.cdale_halt_temperature_tweaks` stops it (and the off-grid caps).
  `sensor.hvac_lift_<zone>` is the lift each IR node reads.
- At full lift and still stalled, the heat pumps can't hold the setpoint; `why` says so.

**The CYD panels:**
- **On-grid:** warmer and cooler change the zone's T. A long press turns the zone's switch off; tapping
  the power icon turns it back on. The panel shows the zone's T (e.g. 70 °F), not the unit's setpoint (e.g. heat 68).
- **Off-grid:** the buttons are hidden ("limp" mode) and the panel shows the hot water left as showers:
  a smooth ramp from red at 0.5 and under, through yellow at 1, to green at 1.5 and over, under the
  "No Grid" warning. The battery ramps the same way from red at 20% through yellow at 60% to green at
  100%, and solar from grey at 0 kW to green at 6 kW. The colours are Material Design's, at 500.

## Off-grid: the gate and the load shed

- **The gate** (`binary_sensor.offgrid_active`) reads the inverter directly: on-grid means grid
  frequency at least 50 Hz and no EPS (backup) output. It turns on after 1 min off-grid and off after
  5 min back on-grid. **If the inverter's ESPHome link is down** (no frequency or EPS reading), it
  falls back on the Emporia grid CTs: any current on the mains (over 0.3 W; on-grid the EV charger's
  display alone pulls about 1 W) means on-grid, none means off-grid. The inverter is always trusted when
  it reports. It's unavailable only when neither reports (alert `grid_unknown`). Its last value is
  restored across an HA restart: if the grid hasn't changed meanwhile it's right at once, with no
  debounce. The water heater and heat pumps follow
  the gate, so they ride out short outages instead of bouncing; only the load shed reacts at once. (It replaces the old
  `electrical_grid_online` and `electrical_battery_saver` sensors.)
- **The load shed** (`sensor.offgrid_load_shed_stage`) only exists off-grid: it is 0 as soon as the
  inverter sees the grid (undebounced, so it already covers the gate's first minute). Off-grid it
  keeps the inverter's output under 10 kW, assuming each sheddable load could jump to its worst case:
  stage 1 turns the water heater off (`binary_sensor.offgrid_load_shed_water_heater`), stage 2 also
  the A-frame and basement heat pumps (`binary_sensor.offgrid_load_shed_aux_heat_pumps`). It steps up
  at once, and back down only after 120 s unchanged with 500 W of room. Only the water-heater and HVAC controllers act on it.

## Off-grid: the solar window and spare solar

The heat pumps and the water heater **never run from the battery**. They use only solar that would
otherwise be wasted:

- **The solar window** (`binary_sensor.offgrid_solar_window`) opens when the battery is at 98% and
  there's spare solar. It closes below 90%, or 10 min after the spare solar ends.
- **Spare solar can't be measured:** with the battery full, the inverter throttles the panels down to
  the load. So `sensor.offgrid_spare_power` *estimates* a budget for the controllable loads:
  1. **a clear-sky ceiling** from the sun's position (`sun.sun`) and the outdoor temperature;
  2. **a throttle detector:** string voltage above a seasonal threshold in good sun means the
     inverter is holding the panels back, so there's room;
  3. **raise:** while the inverter is throttling, raise the budget every 3 min, by at least 500 W or 20% of the gap to
     the ceiling, never above the ceiling minus the house load;
  4. **lower, with the battery as the signal:** a discharge of up to 1.5 kW is tolerated for 10 min (a passing
     cloud); more, or for longer, backs the budget off to the PV reading minus 0.3 kW. The water
     heater's on-pulses are excused: the battery covers them by design.
- **The water heater** gets a share of the budget, 30% by default (`input_number.offgrid_hot_water_share`,
  HA only, not on the CYD), occupied only. An energy credit averages the 5.35 kW on/off element down
  to its share, with no more than about 6 toggles an hour.
- **The heat pumps** get the rest, `(1 − share) × budget`, never minus the element's live draw. That
  would stop and restart the compressors every time the element switched.
  - **They follow the budget through a ladder per outdoor unit.** The units are multi-zone: each
    head asks the outdoor unit for capacity from its own room-minus-setpoint, in 1 °C bands, and the
    outdoor unit sums the heads' requests into a compressor speed. A head below its setpoint asks for
    full capacity however far the setpoint is lowered, so the ladder doesn't move setpoints. Every
    running head holds S (72 °F heat, 71 °F cool), and the rung sets a **demand cap** per head
    (`sensor.hvac_cap_<zone>`). The IR node then reports the room in Follow Me as no colder than
    the setpoint plus the cap (heat), or no warmer (cool), which holds the head's request to that band.
    A room already past the cap is reported as it is, so the unit still regulates near S.
    - Head levels: 0 off; 1-4 capped at +3, +2, +1, 0 °C in heat (0, 1, 2, 3 in cool); 5 uncapped.
    - The 11 rungs raise one head one level at a time: the first head to level 3, then both heads
      alternately, up to both uncapped (`ladder_rungs` in the tunables). With one head switched on,
      its level is the rung.
    - Only turning a head on or off sends an IR command (a beep); moving a cap changes Follow Me,
      which is silent. One rung at a time, alternating between the two units every 5 min.
  - **Moving:** up after 10 min at least 700 W under the allowance, down after 5 min at least 300 W
    over (at once if more than 1.5 kW over), and rung 0 if the allowance is under 0.6 kW.
  - **Head order:** the kitchen before the loft, and the downstairs bedrooms before the upstairs.
  - All of these are starting values, to be tuned with a step-response test.

## On-grid: the water heater

Imports cost more 4-9 PM, when the inverter runs the house from the battery. So, occupied:
- **The element is blocked 4-9 PM** and reheats from 9 PM.
- **It's released early** if the tank-top probe (a DS18B20 on the water-heater node) reads below
  about 125 °F, until it's back above about 135 °F.
- **With no probe reading,** it's released when the estimate falls under 15 gal, until it's back
  above 25 gal.

Vacant, the water heater is off, on-grid or off-grid.

**The decision** (`sensor.water_heater_desired`), in order: vacant (off at once) → the off-grid load shed → grid unknown (off) → off-grid (the share's run
signal, inside the window only) → on-grid occupied (off during the block, otherwise on).

**The hot-water estimate** (`sensor.hot_water_left`) models the tank in 4 stratified layers, × 0.75. The
draw is taken from the well's pumped water, and it re-anchors to full when the heater is satisfied.

## Room temperatures (`hvac_probes.yaml`)

Each zone's `sensor.temp_<zone>` (what the controllers, alerts and log read) is the mean of one
or more probes, in °F. `sensor.hvac_temp_<zone>` carries the same value to the IR node for Follow Me, except
while temperatures are halted (then `unknown`). A probe is left out while it is:
- **missing:** unavailable, unknown or not there;
- **implausible:** outside 20-110 °F;
- **stale:** no report at all for 2 h (a probe can freeze while still "available": ZHA only marks a
  battery device unavailable after 6 h, if ever);
- **stuck:** no report for 45 min while more than 1 °F away from the probes that did report; it then
  stays out until it reports again;
- **an outlier:** with 3 or more good probes, more than 5 °F from their median.

With no good probe left the sensor is unavailable. The IR node rides through 10 min on the last good
reading, then stops Follow Me and the unit runs on its own thermistor (one Pushover, and the log says so); the controllers hold that area. Drops and
returns lasting 2 min are logged (controller `probes`); seconds-long blips (ZHA restarts) aren't.

## When Home Assistant is lost (ESPHome)

Each IR node remembers the last grid state HA told it (`binary_sensor.offgrid_active`, kept in
flash; never heard counts as on-grid). **At boot** the IR nodes start in the fallback straight away,
and HA re-applies its state when it connects. **After 15 min without HA:**

- **last known on-grid:** the house units go to AUTO 20 °C on their own sensor; the A-frame and
  basement go off;
- **last known off-grid:** every unit goes off. Nothing runs from the battery unattended.

**The water heater** node remembers the last grid state and occupancy HA told it
(`binary_sensor.offgrid_active`, `input_boolean.house_awake`, kept in flash; never heard counts as
off-grid / vacant). Its rule without HA: **off when off-grid or vacant; on only when last heard on-grid
and occupied.** At boot it sets the controller by that rule (the switch itself isn't kept in flash:
the off-grid share can toggle it several times an hour), and after 15 min without HA it applies the
rule again if the switch differs. With HA connected, HA's commands decide. The node reboots after 3 h
without the API or wifi.

Follow Me rides through 10 min without HA (an HA reboot or update, typically ~5 min) on the last good room temperature, then
stops, so the unit uses its own thermistor. When HA comes
back it re-applies each zone; that's logged as `reassert`, not as a person's change.

**The panels and the well:** a CYD panel with no Home Assistant for 10 min shows "Smart home system
offline / Check network rack in battery room", bouncing like the away text, until HA is back. The
well pump node keeps the pump as it is when HA is lost. The pump state is kept in flash (written
within a minute of a change, about once a week, so wear isn't a concern), so a reboot or power cut
comes back to the last state; with nothing valid saved it boots off. It doesn't reboot for a lost API,
and reboots after 3 h without wifi.

**The watchdog:** every zone has a read-only view of the unit's real mode: a UART node for four zones,
and the XYE bus node (`esphome/midea/midea-xye.yaml`) for the two bedroom heads, counted only while its
`Online` flag is on. If a zone's real mode and IR mode disagree for 5 min, HA sends a Pushover alert
naming the source and logs it. It never writes to a UART entity.

## Halt switches (`cdale_halt.yaml`)

Three switches for a person to take the automation's hands off quickly. Only a person changes them:
nothing turns them on or off, they never time out, and HA keeps them across a restart. **Alerts and
Pushover notifications are never halted.** Every change is logged (controller `halt`). They act inside
HA only; the ESPHome nodes don't know about them.

- **Halt automated controls** (`input_boolean.cdale_halt_controls`): the well, water-heater and HVAC
  controls change nothing. Modes, setpoints, the water-heater switch, zone targets and zone switches
  stay exactly as they are; the decision sensors keep computing, so their `why` still shows what would
  be done. (HA has no well automation, so nothing there needs stopping today.) The nodes' own
  fallbacks still run: a node that reboots or loses HA for 15 min falls back as usual, and HA doesn't
  re-assert over it while halted. **Released:** treated like an HA restart: the startup pass runs again
  (`resume`), the decisions start fresh, targets and zone switches are reset, and every zone and the
  water heater are re-sent their state, even where it looks unchanged.
- **Halt automated temperatures entirely** (`input_boolean.cdale_halt_temperatures_entirely`): the Follow Me feeds the
  IR nodes read (`sensor.hvac_temp_<zone>`) go `unknown`, as if HA had no room temperature: each node rides
  through 10 min, then stops Follow Me and the unit runs on its own thermistor. HA keeps the real room
  temperatures in `sensor.temp_<zone>`, so the controllers and alerts carry on, and no probe-lost
  alert fires. Modes and setpoints are still sent. A setpoint outside the unit's 17-30 °C range (the
  55 °F vacant setpoint) then holds about 63 °F (17 °C), and the off-grid demand caps do nothing (they
  act through Follow Me). Released: Follow Me resumes.
- **Halt automated temperature tweaks** (`input_boolean.cdale_halt_temperature_tweaks`): Follow Me keeps going, but always
  carries the real room temperature. Stops the on-grid demand lift and the off-grid demand caps. Without
  caps a running head may draw full power, so the off-grid ladder restarts at rung 0 and only switches
  whole heads, each needing 2 kW of room. The offset for a setpoint outside the unit's range (the 55 °F
  vacant setpoint) stays. Released: both start over.
- **Halt automated experiments** (`input_boolean.cdale_halt_experiments`): for experiment
  automations, which must not start, and must stop, while it's on.

## Alerts (Pushover)

`alerts.yaml` sends a Pushover when an alert turns on (and logs it; clearing is only logged), then
**again every 2 h while it stays on** ("still on after N h"). A new room or node joining an alert
that's already on sends one more at once. The IR mode watchdog and a lost room probe repeat the same
way. The grid itself doesn't: off-grid for days sends only "grid lost" and "grid back". Thresholds are
in `sensor.alert_tunables`.

| alert | when |
|---|---|
| `boiler_firing` | the boiler draws over 60 W for 5 min: the heat pumps aren't keeping the house above 40 °F (clears after 2 h without a burn). The boiler is hydronic heating only, so a burn means a cold room; not muted off-grid |
| `house_cold` | a boiler-heated room (all but the A-frame) below 38 °F for 15 min: colder than the boiler should allow (boiler or propane failed?) |
| `battery_low` | off-grid with the battery under 25% for 2 min (clears at 30%) |
| `battery_heating` | off-grid, outside the solar window, the heat pumps over 500 W for 10 min or the element over 1 kW for 2 min |
| `water_leak` | with the sprinkler valve not open, the well pump cycling for 3 h without ever resting 10 min (a steady draw such as a running toilet), or running 30 min nonstop (a burst pipe). Also on the CYD panels with the Andon red, while the house is awake. Set to avoid false alarms, so a leak under ~1 gal/min isn't seen; a 3 h hose or hot-tub fill does alert |
| `node_offline` | an IR node, the water heater, the inverter link or the Emporia monitor unavailable for 30 min |
| `grid_unknown` | neither the inverter nor the Emporia grid CTs report for 10 min: nothing can tell on-grid from off-grid |
| `grid_disagree` | the inverter says off-grid but the Emporia grid CTs still see current (over 0.3 W) for 15 min: the 18kPV's grid fuse or breaker has likely tripped (15 min outlasts the inverter's ~5 min reconnect wait after a real outage) |
| `grid_change` | grid lost and grid back, no repeats (with the battery level, the inverter's grid Hz and L1 V, the Emporia grid CTs' W, and which source the gate used) |

## The decision log

`script.cdale_log` appends one JSON line per record to `/config/cdale_logs/decisions.jsonl` (HA's
File integration). It's never purged, and it's included in backups.

| field | meaning |
|---|---|
| `ts` | when (local ISO time) |
| `schema`, `ver` | the record format (1) and the policy version (`sensor.cdale_policy_version`) |
| `controller` | `hvac`, `water_heater`, `window`, `spare`, `targets`, `watchdog`, `alert`, `probes`, `human`, `halt`, `boot`, `startup`, `snapshot` |
| `rule` | a short stable slug (below) |
| `action`, `area`, `zone`, `from`, `to` | what changed, where, and from what to what |
| `why` | a readable sentence with the numbers |
| `extra` | numbers the controller wanted kept (draw, allowance, rung, credit, ...) |
| `snap` | the house at that moment: grid, occupancy, shed stage, battery, PV and string voltages, house load, the spare-solar estimate, the window, outdoor temperature, each area and zone, the water heater, the share |

- **A snapshot on its own** is written every 10 minutes.
- **A `boot` record** (policy version, HA version, every tunable) is written at each start and after
  each YAML reload.
- **People's changes are logged as `human`:** CYD nudges, zone switches, occupancy, the share and manual
  climate changes. They're told apart from the controllers' own writes by the service-call context.

**Rule slugs:**
- **heat pumps:** `ongrid_occupied_heat`, `ongrid_occupied_cool`, `vacant_heat`, `offgrid_window_heat`,
  `offgrid_window_cool`, `offgrid_vacant_heat`, `offgrid_window_closed`, `starting_mode`, `zone_off`,
  `aux_off`, `load_shed`, `inputs_missing`, `ladder_up`, `ladder_down`, `ladder_floor`, `lift_up`, `lift_down`, `reassert`;
- **targets:** `reset_occupied`, `reset_startup`, `reset_resume`, `grid_return`;
- **water heater:** `vacant`, `load_shed`, `grid_unknown`, `offgrid_no_window`, `offgrid_share`,
  `peak_block`, `probe_release`, `estimate_release`, `no_data_release`, `ongrid_normal`, `off_peak`;
- **window and spare solar:** `window_open`, `window_close`, `raise`, `hold`, `lower`, `cloud_ride` (the spare-solar phases are raise / hold / lower);
- **watchdog:** `ir_uart_mismatch`, `ir_uart_agree`, `ir_xye_mismatch`, `ir_xye_agree`;
- **alerts:** `alert_boiler_firing`, `alert_house_cold`, `alert_battery_low`, `alert_battery_heating`,
  `alert_water_leak`, `alert_node_offline`, `alert_grid_unknown`, `alert_grid_disagree`,
  `alert_grid_change` (actions `alert`, `repeat`, `alert_more`, `cleared`, `grid_lost`, `grid_back`);
- **room probes:** `probe_dropped`, `probe_restored`, `probe_all_lost`, `probe_back`;
- **people:** `human_target`, `human_power`, `human_occupancy`, `human_share`, `human_climate`;
- **halts:** `halt_controls`, `halt_temperatures_entirely`, `halt_experiments` (actions `halt`, `release`);
- **bookkeeping:** `boot`, `reload`, `startup`, `resume` (the pass after a halt; its sends are logged with action `resume`), `startup_halted`, `startup_grid_unknown`, `startup_grid_known`, `snapshot`.

**To summarise a season:**

    python3 -I cdale/tools/decisions.py decisions.jsonl

It prints a timeline, counts per rule, the hours in each mode, the heat↔cool switches per day, and
the water heater's kWh in 4-9 PM.

**Bump the policy version** (`cdale_log.yaml`, `YYYY.MM.DD-N`) with every change to a package, a rule
or a tunable, then restart.
