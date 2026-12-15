# cdale: tasks only the owner can do

A checklist for deploying the packages in this folder and the ESPHome changes that go with them. The
agent writes the files and runs the tests; everything below needs hands on the house or the HA UI.
See `../README.md` for how the pieces fit together.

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
- [ ] `valve.sprinkler_main_valve` (open while irrigating): `hot_water.yaml` ignores well water pumped
      while it's open.
- [ ] `sensor.tze200_a8sdabtg_ts0601_9_bunkrm_temperature`: the air around the tank, for the tank's
      standby loss (`hot_water.yaml`; 55 °F while it has no value).
- [ ] The room temperature sensors the IR nodes use for Follow Me: `sensor.temp_up_loft`,
      `sensor.temp_down_kitchen`, `sensor.temp_up_beds`, `sensor.temp_down_beds`, `sensor.temp_aframe`,
      `sensor.temp_bsmt` (°F; °C is converted).
- [ ] `sensor.18kpv_grid_frequency` keeps a value (e.g. 0 Hz) during an outage. If it goes
      unavailable, so does the off-grid gate: the water heater then goes off (`grid_unknown`) and the
      house heat pumps hold their last state.
- [ ] `sensor.emporia_monitor_boiler_power` and `sensor.emporia_monitor_well_power` (`alerts.yaml`): the
      unit (W or kW), and that the boiler reads about 135 W firing and near 0 W idle.
- [ ] `notify.cdale_decisions`, `notify.pushover`, `sensor.home_assistant_version` (above).

## Deploy

- [ ] Copy the packages in `cdale/ha_packages/` into HA's packages folder and **restart** (a new policy
      version needs a restart; the boot record names it).
- [ ] Flash the IR nodes (`cdale/midea/midea-ir-*.yaml`), the CYD panels (`cdale/cyd/cyd-*.yaml`) and the
      water-heater node (`cdale/aosmith.yaml`).
- [ ] After flashing, check each node's grid memory: it should report `binary_sensor.offgrid_active` and
      keep the last value across a reboot. It starts as off-grid (the safe side) until HA reports.
- [ ] First flash of the IR nodes: the grid memory (`last_grid`) starts as "never heard", treated as
      on-grid, until HA reports. Only that value is kept in flash; setpoints and modes are not.
- [ ] Note the new reboot timeouts on the IR and water-heater nodes: no reboot on a lost API (the
      fallback handles it), and Wi-Fi reboots after 60 min instead of 15, so the 15-min fallback can run.
- [ ] Once nothing else uses it, retire the panels' old `input_boolean.electrical_grid_online` mirror:
      the CYDs now read `binary_sensor.offgrid_active`.
- [ ] Flash the well node (`cdale/well.yaml`): it now keeps the pump as it is when HA is lost.
- [ ] Check a CYD's offline page: stop HA (or unplug the panel's network) for 5 min; it should show
      the offline text bouncing, and return to the right page when HA is back.
- [ ] After deploying, test-fire each alert (e.g. set a state in Developer Tools → States) and check
      the Pushover arrives and the log gets an `alert` record.

## Hardware

- [ ] **Tank-top probe:** wire the DS18B20 to the water-heater node on GPIO14 (with a 4.7 kΩ pull-up to
      3.3 V), on the tank wall under the upper thermostat cover, insulated. **Breaker off: 240 V.**
- [ ] **Calibrate it** (with the agent): ice water against a reference thermometer; a draw test at a
      known flow, logging the probe against a hot tap; as a sanity check only, the reading right
      after the tank is satisfied. Record the results in `aosmith.yaml` as `probe.yaml` does, and set
      the release / resume thresholds (about 125 / 135 °F) in `water_heater.yaml`.

## Experiments (pass 2)

- [ ] The throttle experiment (private notes): tunes the spare-solar estimate (`offgrid_core.yaml`).
- [ ] The heat-pump step-response experiment (private notes): tunes the ladders (`hvac_modes.yaml`).
- [ ] A deliberate off-grid day: the solar window, the spare-solar estimate, the share and the cloud
      ride-through.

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
- **Water heater:** the 10-min minimum between toggles is skipped for load shed, off-grid outside
  the window and an unknown grid. Should going vacant off-grid also skip it?

## Questions for the owner (second pass)

- **Alerts:** is any room (the A-frame?) not heated by the boiler? If it sits below 38 °F all winter,
  drop it from `house_cold`.
- **Alerts:** does the boiler also heat domestic hot water or run a summer purge? Then
  `boiler_firing` fires without the house being cold.
- **Alerts:** off-grid outside the solar window the heat pumps are off by design, so the boiler firing
  is expected. Suppress `boiler_firing` off-grid?
- **Alerts:** should clearing also send a Pushover ("house warm again")? Today it's only logged.
- **Alerts:** is 2 h the right quiet time before `boiler_firing` clears?
- **Water heater:** during the gate's first minute off-grid the water heater still follows on-grid
  rules, protected only by the load shed (as before). Switch it to the undebounced inverter test?
- **Load shed:** the worst-case loads (water heater 5.7 kW, A-frame + basement 4 kW) are carried over;
  the element is 5.35 kW. Keep them?
