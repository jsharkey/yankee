#pragma once

// Fork of ESPHome's midea_ir climate (esphome/components/midea_ir, release
// 2026.11.2), renamed so it can't be confused with the upstream platform.
//
// What's different from upstream: setpoints below (or above) what the unit
// accepts. The unit only takes 17-30C, so for a setpoint outside that range we
// transmit the nearest one it accepts and lie about the room temperature in
// the Follow Me frames by the same amount. Ask for 8C and the unit is told
// 17C, with the room reported 9C warmer than it really is, so it holds the
// real room at about 8C.
//
// The room temperature comes from the climate's `sensor`, which is also shown
// as the current temperature. Follow Me frames are sent when it changes (at
// most every follow_me_min_interval), repeated every follow_me_interval, and
// right after any control frame, always with the last good (non-NaN) reading.
// They stop once the sensor has been NaN or Home Assistant disconnected for
// follow_me_ride_through (an HA reboot rides through). The unit then falls
// back to its own thermistor and holds the setpoint it was actually sent.
// A reading that merely hasn't changed is never treated as stale: Home
// Assistant judges its probes' staleness and sends NaN (unavailable) when it
// has no good one left, so a steady room keeps Follow Me going.
// Follow Me carries whole degrees C, so the room (plus offset) is rounded with
// hysteresis (follow_me_hysteresis): the value sent only changes once the room
// is that far past the halfway point to the next degree. Without it, a room
// sitting near x.5C flips the frame between two degrees on sensor noise, and
// the unit's capacity bands (1C apart, each with 1C of hysteresis) can flip
// with it. A new setpoint skips the hysteresis, so its offset applies at once.
//
// Also different: a demand cap (set_demand_cap), for power control. The unit
// is multi-zone: each head asks the outdoor unit for capacity from its own
// T1 - Ts (Follow Me temperature minus setpoint) in 1C bands, and the outdoor
// unit sums the heads' requests into a compressor frequency. A cap of c holds
// the Follow Me temperature at no less than Ts + c in HEAT (no more than
// Ts + c in COOL), so the head never asks for more than that band's capacity,
// while a room already past the bound is reported as it really is (the unit's
// own regulation near the setpoint is untouched). NaN (the default, and what
// an unavailable HA sensor gives): no cap. Only HEAT and COOL are capped, and
// only while Follow Me is being sent.
//
// Also different: a demand lift (set_demand_lift), the cap's opposite, for a
// room that has stalled short of its setpoint. Measured in heating, a head's
// request tapers off while the room is still a few degrees below the setpoint.
// A lift of n reports the room n degrees C colder than it is, which moves the
// head about n bands up. HEAT only, 0 to DEMAND_LIFT_MAX_C; NaN (the default,
// and what an unavailable HA sensor gives): none. The cap is applied after the
// lift, so with both set the cap wins. Like the cap it only shapes Follow Me,
// so it's silent, and it ends when Follow Me does.
//
// Also different: optional vane selects (vertical_vane_supported /
// horizontal_vane_supported), for units whose remote sends standalone Coolix
// vane commands (B9 F5 xx). These move only the vanes, without resending
// mode, setpoint or fan. With them set, the climate's swing modes use the
// same explicit commands instead of upstream's swing toggle, and the selects
// and swing mode stay in step.

#include "esphome/components/climate_ir/climate_ir.h"
#include "esphome/components/select/select.h"
#include "esphome/core/helpers.h"
#include "esphome/core/preferences.h"
#include "midea_data.h"

namespace esphome::yankee_midea_ir {

// Temperature range the unit itself accepts.
const uint8_t MIDEA_TEMPC_MIN = 17;  // Celsius
const uint8_t MIDEA_TEMPC_MAX = 30;  // Celsius
const uint8_t MIDEA_TEMPF_MIN = 62;  // Fahrenheit
const uint8_t MIDEA_TEMPF_MAX = 86;  // Fahrenheit

// Largest demand lift accepted, whatever Home Assistant asks for.
const float DEMAND_LIFT_MAX_C = 5.0f;

// Default setpoint range offered to Home Assistant; `visual:` can override it.
const float YANKEE_TEMPC_MIN = 7.0f;   // ~45F
const float YANKEE_TEMPC_MAX = 30.0f;  // ~86F

class YankeeMideaIR;

// Option order must match VERTICAL_VANE_OPTIONS / HORIZONTAL_VANE_OPTIONS in
// climate.py: Swing, Stop, then (vertical only) fixed positions top to bottom.
const size_t VANE_SWING = 0;
const size_t VANE_STOP = 1;

class VaneSelect : public select::Select, public Parented<YankeeMideaIR> {
 public:
  enum Axis : uint8_t { VERTICAL, HORIZONTAL };
  explicit VaneSelect(Axis axis) : axis_(axis) {}
  Axis axis() const { return this->axis_; }
  bool swinging() const { return this->has_state() && this->active_index_ == VANE_SWING; }
  /// Load the saved option (or Stop) and publish it, without transmitting.
  void restore();
  /// Save and publish an option, without transmitting.
  void store(size_t index);

 protected:
  void control(size_t index) override;
  Axis axis_;
  ESPPreferenceObject pref_;
};

class YankeeMideaIR final : public climate_ir::ClimateIR {
 public:
  YankeeMideaIR()
      : climate_ir::ClimateIR(
            YANKEE_TEMPC_MIN, YANKEE_TEMPC_MAX, 1.0f, true, true,
            {climate::CLIMATE_FAN_AUTO, climate::CLIMATE_FAN_LOW, climate::CLIMATE_FAN_MEDIUM,
             climate::CLIMATE_FAN_HIGH},
            {climate::CLIMATE_SWING_OFF, climate::CLIMATE_SWING_VERTICAL},
            {climate::CLIMATE_PRESET_NONE, climate::CLIMATE_PRESET_SLEEP, climate::CLIMATE_PRESET_BOOST}) {}

  void setup() override;
  void dump_config() override;

  /// Override control to change settings of the climate device.
  void control(const climate::ClimateCall &call) override;

  /// Set use of Fahrenheit units
  void set_fahrenheit(bool value) {
    this->fahrenheit_ = value;
    this->temperature_step_ = value ? 0.5f : 1.0f;
  }

  void set_follow_me_interval(uint32_t ms) { this->follow_me_interval_ = ms; }
  void set_follow_me_min_interval(uint32_t ms) { this->follow_me_min_interval_ = ms; }
  void set_follow_me_ride_through(uint32_t ms) { this->follow_me_ride_through_ = ms; }
  void set_follow_me_hysteresis(float c) { this->follow_me_hysteresis_ = c; }
  /// Demand cap (C, relative to the setpoint the unit is sent); NaN for none.
  void set_demand_cap(float cap_c);
  float demand_cap() const { return this->demand_cap_; }
  /// Demand lift (whole C the room is reported colder by, in HEAT); NaN for none.
  void set_demand_lift(float lift_c);
  float demand_lift() const { return this->demand_lift_; }

  void set_vertical_vane(VaneSelect *vane) {
    this->vertical_vane_ = vane;
    this->update_swing_modes_();
  }
  void set_horizontal_vane(VaneSelect *vane) {
    this->horizontal_vane_ = vane;
    this->update_swing_modes_();
  }
  /// Move one axis's vanes (called by VaneSelect), keeping swing mode in step.
  void vane_control(VaneSelect::Axis axis, size_t index);

  /// Setpoint (C) the unit is actually sent for the current target.
  float transmitted_target() const;
  /// Amount (C) added to the room temperature in Follow Me frames.
  float follow_me_offset() const { return this->transmitted_target() - this->target_temperature; }

 protected:
  /// Transmit via IR the state of this climate controller.
  void transmit_state() override;
  void transmit_(MideaData &data);
  /// Handle received IR Buffer
  bool on_receive(remote_base::RemoteReceiveData data) override;
  bool on_midea_(const MideaData &data);

  /// Send a Follow Me frame now if the room temperature is usable.
  void send_follow_me_();
  /// Send a Follow Me frame as soon as follow_me_min_interval allows.
  void request_follow_me_();
  bool follow_me_ready_();
  /// The sensor has a value and Home Assistant is connected.
  bool follow_me_healthy_() const;

  bool has_vanes_() const { return this->vertical_vane_ != nullptr || this->horizontal_vane_ != nullptr; }
  void update_swing_modes_();
  /// Swing mode implied by the vane selects.
  climate::ClimateSwingMode vane_swing_mode_() const;
  /// Transmit the Coolix command for one axis's option and store it.
  void send_vane_(VaneSelect *vane, size_t index);
  /// Move the vanes to match a climate swing mode.
  void apply_swing_(climate::ClimateSwingMode mode);

  VaneSelect *vertical_vane_{nullptr};
  VaneSelect *horizontal_vane_{nullptr};

  bool fahrenheit_{false};
  bool swing_{false};
  bool boost_{false};

  uint32_t follow_me_interval_{30000};
  uint32_t follow_me_min_interval_{10000};
  uint32_t follow_me_ride_through_{10 * 60 * 1000};
  float follow_me_hysteresis_{0.25f};  // C past the halfway point before the rounded value moves
  bool have_room_{false};
  float room_c_{NAN};             // last good room temperature
  uint32_t last_healthy_ms_{0};   // last time the sensor had a value with HA connected
  bool riding_through_{false};    // for logging
  float demand_cap_{NAN};         // C above (HEAT) / below (COOL) the setpoint; NaN: none
  float demand_lift_{0.0f};       // C taken off the reported room in HEAT; 0: none
  bool sent_follow_me_{false};
  bool follow_me_active_{false};  // for logging when Follow Me starts/stops
  uint32_t last_follow_me_ms_{0};
  int last_follow_me_temp_{-1};
  // Rounding hysteresis state: the last rounded room + offset (before the
  // demand lift and cap) and the target it was rounded for. Cleared when Follow Me stops.
  bool have_rounded_{false};
  long last_rounded_{0};
  float rounded_for_target_{NAN};
};

}  // namespace esphome::yankee_midea_ir
