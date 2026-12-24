#include "yankee_midea_ir.h"
#include "midea_data.h"
#include "esphome/core/helpers.h"
#include "esphome/core/log.h"
#include "esphome/components/coolix/coolix.h"
#include "esphome/components/remote_base/coolix_protocol.h"
#include <iterator>
#include "esphome/core/defines.h"
#ifdef USE_API
#include "esphome/components/api/api_server.h"
#endif

namespace esphome::yankee_midea_ir {

ESPHOME_LOG_TAG(TAG, "yankee_midea_ir.climate");

void ControlData::set_temp(float temp) {
  uint8_t min;
  if (this->get_fahrenheit()) {
    min = MIDEA_TEMPF_MIN;
    temp = esphome::clamp<float>(celsius_to_fahrenheit(temp), MIDEA_TEMPF_MIN, MIDEA_TEMPF_MAX);
  } else {
    min = MIDEA_TEMPC_MIN;
    temp = esphome::clamp<float>(temp, MIDEA_TEMPC_MIN, MIDEA_TEMPC_MAX);
  }
  this->set_value_(2, lroundf(temp) - min, 31);
}

float ControlData::get_temp() const {
  const uint8_t temp = this->get_value_(2, 31);
  if (this->get_fahrenheit())
    return fahrenheit_to_celsius(static_cast<float>(temp + MIDEA_TEMPF_MIN));
  return static_cast<float>(temp + MIDEA_TEMPC_MIN);
}

void ControlData::fix() {
  // In FAN_AUTO, modes COOL, HEAT and FAN_ONLY bit #5 in byte #1 must be set
  const uint8_t value = this->get_value_(1, 31);
  if (value == 0 || value == 3 || value == 4)
    this->set_mask_(1, true, 32);
  // In FAN_ONLY mode we need to set all temperature bits
  if (this->get_mode_() == MODE_FAN_ONLY)
    this->set_mask_(2, true, 31);
}

void ControlData::set_mode(ClimateMode mode) {
  switch (mode) {
    case ClimateMode::CLIMATE_MODE_OFF:
      this->set_power_(false);
      return;
    case ClimateMode::CLIMATE_MODE_COOL:
      this->set_mode_(MODE_COOL);
      break;
    case ClimateMode::CLIMATE_MODE_DRY:
      this->set_mode_(MODE_DRY);
      break;
    case ClimateMode::CLIMATE_MODE_FAN_ONLY:
      this->set_mode_(MODE_FAN_ONLY);
      break;
    case ClimateMode::CLIMATE_MODE_HEAT:
      this->set_mode_(MODE_HEAT);
      break;
    default:
      this->set_mode_(MODE_AUTO);
      break;
  }
  this->set_power_(true);
}

ClimateMode ControlData::get_mode() const {
  if (!this->get_power_())
    return ClimateMode::CLIMATE_MODE_OFF;
  switch (this->get_mode_()) {
    case MODE_COOL:
      return ClimateMode::CLIMATE_MODE_COOL;
    case MODE_DRY:
      return ClimateMode::CLIMATE_MODE_DRY;
    case MODE_FAN_ONLY:
      return ClimateMode::CLIMATE_MODE_FAN_ONLY;
    case MODE_HEAT:
      return ClimateMode::CLIMATE_MODE_HEAT;
    default:
      return ClimateMode::CLIMATE_MODE_HEAT_COOL;
  }
}

void ControlData::set_fan_mode(ClimateFanMode mode) {
  switch (mode) {
    case ClimateFanMode::CLIMATE_FAN_LOW:
      this->set_fan_mode_(FAN_LOW);
      break;
    case ClimateFanMode::CLIMATE_FAN_MEDIUM:
      this->set_fan_mode_(FAN_MEDIUM);
      break;
    case ClimateFanMode::CLIMATE_FAN_HIGH:
      this->set_fan_mode_(FAN_HIGH);
      break;
    default:
      this->set_fan_mode_(FAN_AUTO);
      break;
  }
}

ClimateFanMode ControlData::get_fan_mode() const {
  switch (this->get_fan_mode_()) {
    case FAN_LOW:
      return ClimateFanMode::CLIMATE_FAN_LOW;
    case FAN_MEDIUM:
      return ClimateFanMode::CLIMATE_FAN_MEDIUM;
    case FAN_HIGH:
      return ClimateFanMode::CLIMATE_FAN_HIGH;
    default:
      return ClimateFanMode::CLIMATE_FAN_AUTO;
  }
}

void YankeeMideaIR::control(const climate::ClimateCall &call) {
  auto swing = call.get_swing_mode();
  if (this->has_vanes_() && swing.has_value() && !call.get_mode().has_value() &&
      !call.get_target_temperature().has_value() && !call.get_fan_mode().has_value() &&
      !call.get_preset().has_value()) {
    // Swing alone: the vane commands are enough, no need to resend (and beep) a control frame.
    this->apply_swing_(*swing);
    this->publish_state();
    return;
  }
  // swing and preset resets after unit powered off
  if (call.get_mode() == climate::CLIMATE_MODE_OFF) {
    this->swing_mode = climate::CLIMATE_SWING_OFF;
    this->preset = climate::CLIMATE_PRESET_NONE;
    for (auto *vane : {this->vertical_vane_, this->horizontal_vane_}) {
      if (vane != nullptr && vane->swinging())
        vane->store(VANE_STOP);
    }
  } else {
    if (this->has_vanes_()) {
      if (swing.has_value())
        this->apply_swing_(*swing);
    } else if (swing.has_value() &&
               ((*swing == climate::CLIMATE_SWING_OFF && this->swing_mode == climate::CLIMATE_SWING_VERTICAL) ||
                (*swing == climate::CLIMATE_SWING_VERTICAL && this->swing_mode == climate::CLIMATE_SWING_OFF))) {
      this->swing_ = true;
    }
    // transmit_state() sends one special command per call, so a swing toggle wins over boost.
    if (!this->swing_) {
      auto preset = call.get_preset();
      if (preset.has_value() &&
          ((*preset == climate::CLIMATE_PRESET_NONE && this->preset == climate::CLIMATE_PRESET_BOOST) ||
           (*preset == climate::CLIMATE_PRESET_BOOST && this->preset == climate::CLIMATE_PRESET_NONE))) {
        this->boost_ = true;
      }
    }
  }
  climate_ir::ClimateIR::control(call);
  if (this->has_vanes_())
    this->swing_mode = this->vane_swing_mode_();
}

void YankeeMideaIR::transmit_(MideaData &data) {
  data.finalize();
  auto transmit = this->transmitter_->transmit();
  remote_base::MideaProtocol().encode(transmit.get_data(), data);
  transmit.perform();
}

void YankeeMideaIR::transmit_state() {
  if (this->swing_) {
    SpecialData data(SpecialData::VSWING_TOGGLE);
    this->transmit_(data);
    this->swing_ = false;
    return;
  }
  if (this->boost_) {
    SpecialData data(SpecialData::TURBO_TOGGLE);
    this->transmit_(data);
    this->boost_ = false;
    return;
  }
  ControlData data;
  data.set_fahrenheit(this->fahrenheit_);
  data.set_temp(this->target_temperature);
  data.set_mode(this->mode);
  data.set_fan_mode(this->fan_mode.value_or(ClimateFanMode::CLIMATE_FAN_AUTO));
  data.set_sleep_preset(this->preset == climate::CLIMATE_PRESET_SLEEP);
  data.fix();
  this->transmit_(data);
  if (this->sensor_ == nullptr) {
    if (fabsf(this->follow_me_offset()) > 0.5f)  // more than rounding
      ESP_LOGW(TAG, "Target %.1fC is outside the unit's range and no sensor is set; unit holds %.1fC",
               this->target_temperature, this->transmitted_target());
    return;
  }
  // Follow Me right behind the control frame, so the unit sees the new offset at once.
  this->set_timeout("follow_me_after_control", 500, [this]() { this->send_follow_me_(); });
}

bool YankeeMideaIR::on_receive(remote_base::RemoteReceiveData data) {
  auto midea = remote_base::MideaProtocol().decode(data);
  if (midea.has_value())
    return this->on_midea_(*midea);
  return coolix::CoolixClimate::on_coolix(this, data);
}

bool YankeeMideaIR::on_midea_(const MideaData &data) {
  char buf[MideaData::TO_STR_BUFFER_SIZE];
  ESP_LOGV(TAG, "Decoded Midea IR data: %s", data.to_str(buf));
  if (data.type() == MideaData::MIDEA_TYPE_CONTROL) {
    const ControlData status = data;
    if (status.get_mode() != climate::CLIMATE_MODE_FAN_ONLY)
      this->target_temperature = status.get_temp();
    this->mode = status.get_mode();
    this->fan_mode = status.get_fan_mode();
    if (status.get_sleep_preset()) {
      this->preset = climate::CLIMATE_PRESET_SLEEP;
    } else if (this->preset == climate::CLIMATE_PRESET_SLEEP) {
      this->preset = climate::CLIMATE_PRESET_NONE;
    }
    this->publish_state();
    return true;
  }
  if (data.type() == MideaData::MIDEA_TYPE_SPECIAL) {
    switch (data[1]) {
      case SpecialData::VSWING_TOGGLE:
        this->swing_mode = this->swing_mode == climate::CLIMATE_SWING_VERTICAL ? climate::CLIMATE_SWING_OFF
                                                                               : climate::CLIMATE_SWING_VERTICAL;
        break;
      case SpecialData::TURBO_TOGGLE:
        this->preset = this->preset == climate::CLIMATE_PRESET_BOOST ? climate::CLIMATE_PRESET_NONE
                                                                     : climate::CLIMATE_PRESET_BOOST;
        break;
    }
    this->publish_state();
    return true;
  }

  return false;
}

void YankeeMideaIR::setup() {
  climate_ir::ClimateIR::setup();
  for (auto *vane : {this->vertical_vane_, this->horizontal_vane_}) {
    if (vane != nullptr)
      vane->restore();
  }
  if (this->has_vanes_())
    this->swing_mode = this->vane_swing_mode_();
  if (this->sensor_ == nullptr)
    return;
  this->sensor_->add_on_state_callback([this](float state) {
    if (std::isnan(state))
      return;  // keep the last good reading; follow_me_ready_ rides through
    this->have_room_ = true;
    this->room_c_ = state;
    this->request_follow_me_();
  });
  if (this->follow_me_interval_ > 0)
    this->set_interval("follow_me_keepalive", this->follow_me_interval_, [this]() { this->send_follow_me_(); });
}

void YankeeMideaIR::dump_config() {
  climate_ir::ClimateIR::dump_config();
  ESP_LOGCONFIG(TAG,
                "  Unit range: %u-%uC\n"
                "  Follow Me: %s\n"
                "  Follow Me interval: %" PRIu32 " ms (min %" PRIu32 " ms)\n"
                "  Follow Me ride-through: %" PRIu32 " ms\n"
                "  Follow Me hysteresis: %.2fC",
                MIDEA_TEMPC_MIN, MIDEA_TEMPC_MAX, this->sensor_ != nullptr ? "from sensor" : "off",
                this->follow_me_interval_, this->follow_me_min_interval_, this->follow_me_ride_through_,
                this->follow_me_hysteresis_);
  LOG_SELECT("  ", "Vertical vane", this->vertical_vane_);
  LOG_SELECT("  ", "Horizontal vane", this->horizontal_vane_);
}

float YankeeMideaIR::transmitted_target() const {
  // Run the target through the same encoding transmit_state() uses, so the
  // offset always matches what the unit was really told.
  ControlData data;
  data.set_fahrenheit(this->fahrenheit_);
  data.set_temp(this->target_temperature);
  return data.get_temp();
}

bool YankeeMideaIR::follow_me_healthy_() const {
  if (std::isnan(this->sensor_->state))
    return false;
#ifdef USE_API
  // The sensor comes from Home Assistant; without a live connection its value
  // can't be trusted to be current.
  if (api::global_api_server == nullptr || !api::global_api_server->is_connected(true))
    return false;
#endif
  return true;
}

bool YankeeMideaIR::follow_me_ready_() {
  if (this->sensor_ == nullptr || !this->have_room_ || std::isnan(this->room_c_))
    return false;
  const uint32_t now = millis();
  if (this->follow_me_healthy_()) {
    if (this->riding_through_)
      ESP_LOGI(TAG, "Room temperature back after %" PRIu32 " s", (now - this->last_healthy_ms_) / 1000);
    this->riding_through_ = false;
    this->last_healthy_ms_ = now;
    return true;
  }
  // No value or no Home Assistant (rebooting?): keep the last good reading
  // for follow_me_ride_through, then let the unit use its own thermistor.
  if (now - this->last_healthy_ms_ < this->follow_me_ride_through_) {
    if (!this->riding_through_)
      ESP_LOGW(TAG, "Room temperature missing or Home Assistant disconnected; riding through on %.1fC "
                    "for up to %" PRIu32 " s", this->room_c_, this->follow_me_ride_through_ / 1000);
    this->riding_through_ = true;
    return true;
  }
  return false;
}

void YankeeMideaIR::request_follow_me_() {
  const uint32_t elapsed = millis() - this->last_follow_me_ms_;
  if (!this->sent_follow_me_ || elapsed >= this->follow_me_min_interval_) {
    this->cancel_timeout("follow_me_pending");
    this->send_follow_me_();
  } else {
    this->set_timeout("follow_me_pending", this->follow_me_min_interval_ - elapsed,
                      [this]() { this->send_follow_me_(); });
  }
}

void YankeeMideaIR::set_demand_cap(float cap_c) {
  const bool same = (std::isnan(cap_c) && std::isnan(this->demand_cap_)) || cap_c == this->demand_cap_;
  if (same)
    return;
  if (std::isnan(cap_c)) {
    ESP_LOGI(TAG, "Demand cap cleared");
  } else {
    ESP_LOGI(TAG, "Demand cap %+.0fC", cap_c);
  }
  this->demand_cap_ = cap_c;
  this->request_follow_me_();
}

void YankeeMideaIR::set_demand_lift(float lift_c) {
  const float lift = std::isnan(lift_c) ? 0.0f : roundf(esphome::clamp(lift_c, 0.0f, DEMAND_LIFT_MAX_C));
  if (lift == this->demand_lift_)
    return;
  ESP_LOGI(TAG, "Demand lift %.0fC", lift);
  this->demand_lift_ = lift;
  this->request_follow_me_();
}

void YankeeMideaIR::send_follow_me_() {
  if (!this->follow_me_ready_()) {
    if (this->follow_me_active_) {
      ESP_LOGW(TAG, "Follow Me stopped (no room temperature from Home Assistant, or disconnected, "
                    "past the ride-through); "
                    "unit falls back to its own sensor and holds %.1fC",
               this->transmitted_target());
      this->follow_me_active_ = false;
    }
    this->have_rounded_ = false;  // the next start rounds afresh
    return;
  }
  const float room = this->room_c_;
  const float offset = this->follow_me_offset();
  // FollowMeData carries whole degrees C, 0-37. Round with hysteresis: keep
  // the last value until room + offset is more than half a degree plus
  // follow_me_hysteresis away from it. A changed target rounds afresh.
  const float v = room + offset;
  long t;
  if (this->have_rounded_ && this->rounded_for_target_ == this->target_temperature &&
      fabsf(v - static_cast<float>(this->last_rounded_)) < 0.5f + this->follow_me_hysteresis_) {
    t = this->last_rounded_;
  } else {
    t = lroundf(v);
  }
  this->have_rounded_ = true;
  this->last_rounded_ = t;
  this->rounded_for_target_ = this->target_temperature;
  // Demand lift: report the room colder than it is, so the head asks for more.
  const bool lifted = this->demand_lift_ > 0.0f && this->mode == climate::CLIMATE_MODE_HEAT;
  if (lifted)
    t -= lroundf(this->demand_lift_);
  // Demand cap (after the lift, so it wins): report the room no colder (HEAT) / no warmer (COOL) than the
  // setpoint the unit holds plus the cap, so the head's capacity request
  // stays in that band or below.
  const float cap = this->demand_cap_;
  bool capped = false;
  if (!std::isnan(cap) && (this->mode == climate::CLIMATE_MODE_HEAT || this->mode == climate::CLIMATE_MODE_COOL)) {
    const long bound = lroundf(this->transmitted_target()) + lroundf(cap);
    if (this->mode == climate::CLIMATE_MODE_HEAT ? t < bound : t > bound) {
      t = bound;
      capped = true;
    }
  }
  const int temp = static_cast<int>(esphome::clamp<long>(t, 0, 37));
  FollowMeData data(static_cast<uint8_t>(temp));
  this->transmit_(data);
  this->sent_follow_me_ = true;
  this->last_follow_me_ms_ = millis();
  if (!this->follow_me_active_ || temp != this->last_follow_me_temp_) {
    ESP_LOGD(TAG, "Follow Me %dC (room %.1fC %+.1fC offset%s%s; target %.1fC, unit told %.1fC)", temp, room, offset,
             lifted ? ", demand lift" : "", capped ? ", demand cap" : "", this->target_temperature, this->transmitted_target());
  } else {
    ESP_LOGV(TAG, "Follow Me %dC (keepalive)", temp);
  }
  this->follow_me_active_ = true;
  this->last_follow_me_temp_ = temp;
}

// Coolix vane commands, sent as two identical frames like the remote does.
static const uint32_t VANE_VERTICAL_CODES[] = {
    0xB9F504,  // Swing
    0xB9F505,  // Stop
    0xB9F52A,  // Position 1 (top)
    0xB9F52B,  // Position 2
    0xB9F52C,  // Position 3
    0xB9F52D,  // Position 4
    0xB9F52E,  // Position 5 (bottom)
};
static const uint32_t VANE_HORIZONTAL_CODES[] = {
    0xB9F507,  // Swing
    0xB9F508,  // Stop
};

void VaneSelect::restore() {
  this->pref_ = this->make_entity_preference<size_t>();
  size_t index = VANE_STOP;
  if (!this->pref_.load(&index) || !this->has_index(index))
    index = VANE_STOP;
  this->publish_state(index);
}

void VaneSelect::store(size_t index) {
  this->pref_.save(&index);
  this->publish_state(index);
}

void VaneSelect::control(size_t index) { this->parent_->vane_control(this->axis_, index); }

void YankeeMideaIR::update_swing_modes_() {
  climate::ClimateSwingModeMask modes{climate::CLIMATE_SWING_OFF};
  if (this->vertical_vane_ != nullptr)
    modes.insert(climate::CLIMATE_SWING_VERTICAL);
  if (this->horizontal_vane_ != nullptr)
    modes.insert(climate::CLIMATE_SWING_HORIZONTAL);
  if (this->vertical_vane_ != nullptr && this->horizontal_vane_ != nullptr)
    modes.insert(climate::CLIMATE_SWING_BOTH);
  this->swing_modes_ = modes;
}

climate::ClimateSwingMode YankeeMideaIR::vane_swing_mode_() const {
  const bool v = this->vertical_vane_ != nullptr && this->vertical_vane_->swinging();
  const bool h = this->horizontal_vane_ != nullptr && this->horizontal_vane_->swinging();
  if (v && h)
    return climate::CLIMATE_SWING_BOTH;
  if (v)
    return climate::CLIMATE_SWING_VERTICAL;
  if (h)
    return climate::CLIMATE_SWING_HORIZONTAL;
  return climate::CLIMATE_SWING_OFF;
}

void YankeeMideaIR::send_vane_(VaneSelect *vane, size_t index) {
  const bool vertical = vane->axis() == VaneSelect::VERTICAL;
  const size_t count = vertical ? std::size(VANE_VERTICAL_CODES) : std::size(VANE_HORIZONTAL_CODES);
  if (index >= count)
    return;
  const uint32_t code = vertical ? VANE_VERTICAL_CODES[index] : VANE_HORIZONTAL_CODES[index];
  ESP_LOGD(TAG, "%s vane: %s (Coolix 0x%06" PRIX32 ")", vertical ? "Vertical" : "Horizontal", vane->option_at(index),
           code);
  auto transmit = this->transmitter_->transmit();
  remote_base::CoolixProtocol().encode(transmit.get_data(), remote_base::CoolixData(code, code));
  transmit.perform();
  vane->store(index);
}

void YankeeMideaIR::apply_swing_(climate::ClimateSwingMode mode) {
  const bool want_v = mode == climate::CLIMATE_SWING_VERTICAL || mode == climate::CLIMATE_SWING_BOTH;
  const bool want_h = mode == climate::CLIMATE_SWING_HORIZONTAL || mode == climate::CLIMATE_SWING_BOTH;
  // Only touch an axis whose swing actually changes, so a fixed position survives.
  if (this->vertical_vane_ != nullptr && want_v != this->vertical_vane_->swinging())
    this->send_vane_(this->vertical_vane_, want_v ? VANE_SWING : VANE_STOP);
  if (this->horizontal_vane_ != nullptr && want_h != this->horizontal_vane_->swinging())
    this->send_vane_(this->horizontal_vane_, want_h ? VANE_SWING : VANE_STOP);
  this->swing_mode = this->vane_swing_mode_();
}

void YankeeMideaIR::vane_control(VaneSelect::Axis axis, size_t index) {
  auto *vane = axis == VaneSelect::VERTICAL ? this->vertical_vane_ : this->horizontal_vane_;
  if (vane == nullptr)
    return;
  this->send_vane_(vane, index);
  this->swing_mode = this->vane_swing_mode_();
  this->publish_state();
}

}  // namespace esphome::yankee_midea_ir
