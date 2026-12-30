# cdale: tasks only the owner can do

A checklist for deploying the packages in this folder and the ESPHome changes that go with them. The
agent writes the files and runs the tests; everything below needs hands on the house or the HA UI.
See `README.md` for how the pieces fit together.

## Before the first deploy

- [ ] **Decision log file.** In the HA UI, add the **File** integration as a *notify* entity writing
      `/config/cdale_logs/decisions.jsonl`, with the **timestamp option off**. Create the folder.
      Tell the agent the notify entity's ID; until then `cdale_log.yaml` uses the placeholder
      `notify.cdale_decisions`.
- [ ] **Allowlist the log folder** in `configuration.yaml` (a package can't set this):
      ```yaml
      homeassistant:
        allowlist_external_dirs:
          - /config/cdale_logs
      ```
- [ ] **Pushover:** confirm the notify service name for the IR watchdog and the alerts (placeholder
      `notify.pushover` in `hvac_watchdog.yaml` and `alerts.yaml`).
- [ ] **HA version sensor:** the boot record reads `sensor.home_assistant_version` (placeholder). Add the
      Version integration, or name the sensor you already have.
- [ ] **Room probes: fill them in.** In `hvac_probes.yaml`, replace each
      `sensor.placeholder_<zone>_temperature` with the real Zigbee probe(s) for that zone, one or more
      per zone (°F or °C), for `up_loft`, `down_kitchen`, `up_beds`, `down_beds`, `aframe` and `bsmt`.
      Each zone's list is written once, in its `&src_<zone>` anchor.
- [ ] **Room probes: delete the old helpers first.** If `sensor.temp_up_loft`, `sensor.temp_down_kitchen`,
      `sensor.temp_up_beds`, `sensor.temp_down_beds`, `sensor.temp_aframe` or `sensor.temp_bsmt` (or a
      `sensor.hvac_temp_<zone>`) already exist (min/max or template helpers in the UI), delete them before
      deploying, or HA names the package's sensors `..._2` and the automations and IR nodes keep reading
      the old ones.
- [ ] **Room probes: check reporting.** In Developer Tools → States, each probe's `last_reported`
      should move at least hourly even when the temperature is steady. A probe silent for 2 h is
      dropped as `stale`; if one of yours is quieter than that when healthy, raise `STALE_MIN`.
- [ ] **Retire the existing UI automations** that touch the heat pumps, the water heater or
      `input_boolean.house_awake`: the old vacant setback, vacation switching and the load-shed
      actions. The packages replace them; both running would fight.
- [ ] **Retire the old grid sensors.** `binary_sensor.electrical_grid_online`,
      `binary_sensor.electrical_battery_saver`, `sensor.electrical_load_shed_stage` and
      `binary_sensor.electrical_load_shed_*` are gone. Repoint any UI automation, dashboard or history
      card to `binary_sensor.offgrid_active`, `sensor.offgrid_load_shed_stage` and
      `binary_sensor.offgrid_load_shed_*`, then delete the orphaned registry entries.

## Confirm placeholder entities

- [ ] **Dump the entity list for the agent to reconcile.** In HA, Developer Tools → Template, paste
      the template below and send the agent the output. Give it to the agent privately (in chat, or
      the private repo), **not in this public repo**: some entity IDs contain people's names. The
      agent then checks every entity the packages and ESPHome configs read against it, and reports
      anything missing, misnamed or in unexpected units.
      ```jinja
      {% for s in states | sort(attribute='entity_id') -%}
      {{ s.entity_id }} | {{ s.state }} | {{ s.attributes.unit_of_measurement | default('') }} | {{ s.name }}
      {% endfor %}
      ```

Each of these is a guess in the YAML, marked `# PLACEHOLDER`. Confirm the ID (and, where noted, the
units or sign), or give the right one.

- [ ] `switch.water_heater`: the AO Smith node's switch (`aosmith.yaml`, `name: None`, so its ID follows
      the device name).
- [ ] `sensor.emporia_monitor_total_power` is measured at the grid service (import +, export −), and
      `sensor.18kpv_eps_power` reads 0 on-grid. The on-grid house load is worked out from them.
- [ ] `valve.sprinkler_main_valve` (open while irrigating): `water_heater_model.yaml` ignores well water pumped
      while it's open.
- [ ] `sensor.18kpv_grid_frequency` keeps a value (e.g. 0 Hz) during an outage. If it goes
      unavailable, the off-grid gate falls back on the Emporia grid CTs (below); only with both gone
      is the gate unavailable (alert `grid_unknown`): the water heater then goes off (`grid_unknown`)
      and the house heat pumps hold their last state.
- [ ] **Emporia grid CTs:** `EMPORIA_GRID_MIN_W` is 0.3 W (on-grid the mains carry at least ~1 W, 0.5-2.4 W,
      from the EV charger's display). Once, during an outage (or with the main breaker off), check the
      Phase A / B power read below 0.3 W; if they don't, tell the agent.
- [ ] **The inverter's reconnect wait** after the grid returns (about 5 min): `grid_disagree` waits 15 min
      so a real outage's return doesn't trip it. If the 18kPV waits longer, raise `GRID_DISAGREE_MIN`.
- [ ] `sensor.emporia_monitor_boiler_power` and `sensor.emporia_monitor_well_power` (`alerts.yaml`): the
      unit (W or kW), and that the boiler reads about 135 W firing and near 0 W idle.
- [ ] `notify.cdale_decisions`, `notify.pushover`, `sensor.home_assistant_version` (above).
- [ ] **House notifications** (`common/ha/packages/panel_notify.yaml`): they go to the phones, which are
      found by themselves (every companion-app device; label a device "No notify" to leave it out, e.g.
      one without push), and to `notify.pushover` (as above) once **Pushover configured**
      (`input_boolean.house_notify_pushover`, new, starts off) is turned on. The CYD panels and the Andon
      only get messages that ask for an Andon colour, and only while `input_boolean.house_awake` is on.
- [ ] **XYE (bedroom heads), `hvac_watchdog.yaml`:** `sensor.upstairs_bedrooms_heat_pump_xye_mode`,
      `binary_sensor.upstairs_bedrooms_heat_pump_xye_online` and the `downstairs_bedrooms` pair (from the
      XYE node's device names plus "Mode" / "Online"). Once, check that a bedroom head set to HEAT over
      IR reads `heat` in its XYE Mode within a couple of minutes (and `off` when sent off).
- [ ] **COP sensors (`hvac_cop.yaml`):** they now count only while the unit's area is requested HEAT
      (`sensor.hvac_<area>_desired` = heat), not on the old outdoor-colder-than-indoor guess. Any
      dashboard or history that used `binary_sensor.heat_pump_heating_mode` still works (now: any area
      requested HEAT, no 10-min debounce); the per-unit flags are `binary_sensor.heat_pump_<unit>_heating`.

## Deploy

- [ ] **Renamed packages:** if HA's packages folder still has `heatpumps.yaml`, `hvac_modes.yaml`,
      `hvac_targets.yaml`, `water_heater.yaml` or `hot_water.yaml`, delete them: they're now
      `hvac_cop.yaml`, `hvac_control.yaml`, `hvac_settings.yaml`, `water_heater_control.yaml` and
      `water_heater_model.yaml`. Leaving both would load every entity twice. Entity IDs don't change.
- [ ] Copy the packages in `cdale/ha/packages/` into HA's packages folder and **restart** (a new policy
      version needs a restart; the boot record names it).
- [ ] Flash the IR nodes (`cdale/esphome/midea/midea-ir-*.yaml`), the CYD panels (`cdale/esphome/cyd/cyd-*.yaml`) and the
      water-heater node (`cdale/esphome/aosmith.yaml`).
- [ ] After flashing, check each IR node's grid memory: it should report `binary_sensor.offgrid_active` and
      keep the last value across a reboot. It starts as off-grid (the safe side) until HA reports.
- [ ] First flash of the IR nodes: the grid memory (`last_grid`) starts as "never heard", treated as
      on-grid, until HA reports. Only that value is kept in flash; setpoints and modes are not.
- [ ] Flash the IR nodes again after this pass: the node no longer stops Follow Me for a room
      temperature that just hasn't changed (`follow_me_timeout` is gone; HA's probe staleness decides,
      and an unavailable `sensor.hvac_temp_<zone>` stops Follow Me after the ride-through), and the
      ride-through is now 10 min (an HA update takes ~5). Flash the CYDs too: the offline page now waits
      10 min, and the panel shows the zone's T (`hvac_target_<zone>`), not the unit's setpoint.
- [ ] Note the new reboot timeouts: the IR nodes don't reboot on a lost API (the fallback handles it)
      and Wi-Fi reboots after 60 min instead of 15, so the 15-min fallback can run. The water-heater
      and well nodes reboot after 3 h without the API or wifi (the well: wifi only).
- [ ] Once nothing else uses it, retire the panels' old `input_boolean.electrical_grid_online` mirror:
      the CYDs now read `binary_sensor.offgrid_active`.
- [ ] The IR nodes now take a demand cap from `sensor.hvac_cap_<zone>` (the off-grid ladder). Check
      on one node: the sensor is unknown on-grid (the node logs nothing); set off-grid in the ladder,
      the node logs `Demand cap +3C` and its Follow Me lines say `demand cap` while the room is
      colder than the bound.
- [ ] Flash the well node (`cdale/esphome/well.yaml`): it now keeps the pump as it is when HA is lost, kept in
      flash across a reboot (off if nothing valid is saved). Check: switch the pump on, wait 1 min (the
      flash write interval), power-cycle the node with HA stopped; it should come back on.
- [ ] Flash the water-heater node (`cdale/esphome/aosmith.yaml`): its switch is no longer kept in flash; it
      remembers the last grid state and occupancy instead, and without HA (at boot, and after 15 min)
      it's off unless last heard on-grid AND occupied. The first boot after flashing has heard neither
      yet, so it starts off until HA connects and sends its state. Check: with the house occupied and
      on-grid, stop HA and reboot the node: it should log `Boot default: on` and the controller go to
      normal; set vacant (or off-grid), let the node hear it, stop HA, reboot: `Boot default: off`.
- [ ] Check a CYD's offline page: stop HA (or unplug the panel's network) for 10 min; it should show
      the offline text bouncing, and return to the right page when HA is back.
- [ ] **Halt switches** (`cdale_halt.yaml`): add `input_boolean.cdale_halt_controls`,
      `input_boolean.cdale_halt_temperatures_entirely`, `input_boolean.cdale_halt_temperature_tweaks` and
      `input_boolean.cdale_halt_experiments` to a dashboard
      where they're quick to reach (HA only; nothing to flash). Check once: turn on Halt automated
      controls, change a zone target or occupancy, and confirm nothing is sent (no beep, no `hvac`
      records); turn it off and confirm a `resume` pass re-sends every zone (one beep each) and the water
      heater. Turn on Halt automated temperatures entirely: `sensor.hvac_temp_<zone>` reads unknown, and after the
      10-min ride-through each IR node logs `Follow Me stopped`; off again: Follow Me resumes. Alerts
      keep coming throughout, and no "Room probe lost" fires.
- [ ] **Follow Me feed renamed:** the IR nodes now read `sensor.hvac_temp_<zone>` (hvac_probes.yaml),
      which goes unknown during a temperature halt; `sensor.temp_<zone>` stays the real room temperature
      for automations and dashboards. Reflash the IR nodes (`cdale/esphome/midea/midea-ir-*.yaml`); until then
      they keep reading `sensor.temp_<zone>` and work as before, except that the temperature halt
      doesn't reach them.
- [ ] **Follow Me rounding hysteresis:** reflash the IR nodes (`cdale/esphome/midea/midea-ir-*.yaml`). The
      whole-degree Follow Me value now only moves once the room (plus the setpoint offset) is
      `follow_me_hysteresis` (0.25 °C, ~0.45 °F) past the halfway point, so noise near x.5 °C no longer
      flips it every 10 s (which could flip the head's capacity band with it). A new setpoint still
      applies at once. Check: the node's `Follow Me NC` debug lines should change only on real moves.
- [ ] **Demand lift** (`hvac_control.yaml`; on by default). Reload the packages and reflash the IR
      nodes (`cdale/esphome/midea/midea-ir-*.yaml`): a node starts lifting as soon as it's flashed. Then, on a cold day with the house stalled short of its
      setpoint:
      1. **First, if the outdoor board is safely reachable** (mains voltage inside: touch nothing but the
         SW1 button), read its display. SW1 presses: 8 and 9 the two heads' capacity demand codes, 13 the
         total, 14 and 15 the frequency before and after limits, 22 and 23 the room temperatures it has,
         42 what's limiting it. Low codes mean the lift should help; a limit on 42 means it may not.
      2. After 30 min `sensor.hvac_lift_up_beds` goes to 1,
         the node logs `Demand lift 1C`, and the unit's watts should rise.
      3. Watch the kitchen and loft unit too. It's the less certain one: its taper didn't fit the
         bedrooms' pattern. If anything misbehaves, `input_boolean.cdale_halt_temperature_tweaks` stops it.
- [ ] **Panel notifications:** copy `common/ha/packages/panel_notify.yaml` into HA's packages folder and flash
      the CYD panels. The panels need
      "Allow the device to perform Home Assistant actions" on (already on for the zone buttons). Check, in
      Developer Tools → Actions, with the house awake:
      `script.house_notify` with `message: Test`, `title: Hello` (in the box's title bar) and
      `andon: blue` (without an Andon colour a message skips the panels), then OK on
      one panel: every panel and phone clears.
      With `data: {actions: [{action: T_YES, title: "Yes"}, {action: T_NO, title: "No"}]}`: Developer
      Tools → Events, listening to `mobile_app_notification_action`, shows `T_YES` with `panel: <zone>`
      when Yes is tapped on a panel. While a message shows the backlight stays at 100%; with the house
      asleep it waits and shows once the house is woken. `sensor.panel_notifications` is the queue.
- [ ] **Problem, smoke and Zigbee alerts:** copy `problem.yaml`, `smoke.yaml` and `zigbee.yaml` from
      `common/ha/packages/` into HA's packages folder, next to `panel_notify.yaml`, and with them the updated
      `alerts.yaml` (it marks the water leak as having its own alert).
      1. Delete any automation made in the HA UI that alerts on `binary_sensor.zigbee_device_offline` or
         `binary_sensor.critical_outlet_off`: `zigbee.yaml` now sends those itself.
      2. In Developer Tools → States, filter on `device_class: problem`, and label any sensor that shouldn't
         alert "No notify" (e.g. the BBQ thermometers).
      3. Press a smoke detector's test button (if its entity goes on for a test) and check each phone sounds
         even when silenced; iOS asks once to allow critical alerts.
- [ ] After deploying, test-fire each alert (e.g. set a state in Developer Tools → States) and check
      the Pushover arrives and the log gets an `alert` record. Alerts now repeat every 2 h while on
      (`repeat` records); the grid lost / back messages don't.
- [ ] After a restart, check the log: a `startup` record a few minutes after `boot` (it waits for the
      grid state, about 5 min on-grid) naming the grid and occupancy, then the zones applied.

## Hardware

- [ ] **Tank-top probe:** wire the DS18B20 to the water-heater node on GPIO14 (with a 4.7 kΩ pull-up to
      3.3 V), on the tank wall under the upper thermostat cover, insulated. **Breaker off: 240 V.**
- [ ] **Calibrate it** (with the agent): ice water against a reference thermometer; a draw test at a
      known flow, logging the probe against a hot tap; as a sanity check only, the reading right
      after the tank is satisfied. Record the results in `aosmith.yaml` as `probe.yaml` does, and set
      the release / resume thresholds (about 125 / 135 °F) in `water_heater_control.yaml`.

## Experiments (pass 2)

- [ ] The throttle experiment (private notes): tunes the spare-solar estimate (`offgrid_core.yaml`).
- [ ] The heat-pump step-response experiment (private notes): tunes the ladders (`hvac_control.yaml`).
      **Now also the ladder step test:** on a cold sunny day (or on-grid, with the area forced into
      the ladder), hold each rung for 20 min and log the outdoor unit's watts, the outdoor temperature
      and the caps (and, for the bedroom heads, the XYE coil and room readings). One head alone
      (its levels 1-5) and then both. That maps each head level to watts
      and checks the guess behind the caps: the unit's band edges are whole degrees and so are the
      caps, so a cap can land on either side of an edge. Adjust `ladder_heat_caps_c` /
      `ladder_cool_caps_c` until each level is a distinct, rising step, and size
      `ladder_up_margin_w` to about one step. Watch for a level-1 head that asks for nothing (the
      compressor stops).
- [ ] A deliberate off-grid day: the solar window, the spare-solar estimate, the share and the cloud
      ride-through.
- [ ] **Room sensor check.** Put a calibrated DS18B20 right next to the Zigbee room sensors that feed
      the IR nodes' Follow Me, for at least a night, then send the agent the history export. Ideally
      all of them together in one spot for 24 h (one offset per sensor), and once somewhere colder
      (slope). The same test at mahog found both Zigbee sensors reading about **+1.0 °F warm**, lagging
      6-10 min, and within about 0.1 °F otherwise. If cdale's read warm too, the house runs about 1 °F
      cooler than the setpoints suggest.

## Questions for the owner (from the first pass)

- **CYD:** the basement panel keeps its dummy right zone (as before). OK?
- **Spare solar:** no throttle detection within 8° of the western horizon, a stand-in for "the last
  hour before the terrain cuts the sun" (less than an hour in summer). Tune after the throttle
  experiment?
- **Spare solar:** on-grid, `throttled` is computed rather than forced off, to show the detector stays
  quiet. OK?
- **Ladders:** a step into rung 0 waits 10 min from the ladder's last move (compressor protection);
  only upward moves wait for the ladder's 5-min slot. Is that the intent?
- **Ladders/apply:** a setpoint within 1 °F of the unit's reported setpoint counts as equal, because
  the units round to whole °C (this only prevents re-sending IR; nothing is rounded).

## Questions for the owner (second pass)

- **Alerts:** should clearing also send a Pushover ("house warm again")? Today it's only logged.
- **Alerts:** is 2 h the right quiet time before `boiler_firing` clears?
