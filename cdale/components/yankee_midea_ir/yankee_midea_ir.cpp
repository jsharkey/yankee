#include "yankee_midea_ir.h"
#include "midea_data.h"
#include "esphome/core/helpers.h"
#include "esphome/core/log.h"
#include "esphome/components/coolix/coolix.h"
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
  // swing and preset resets after unit powered off
  if (call.get_mode() == climate::CLIMATE_MODE_OFF) {
    this->swing_mode = climate::CLIMATE_SWING_OFF;
    this->preset = climate::CLIMATE_PRESET_NONE;
  } else {
    auto swing = call.get_swing_mode();
    if (swing.has_value() &&
        ((*swing == climate::CLIMATE_SWING_OFF && this->swing_mode == climate::CLIMATE_SWING_VERTICAL) ||
         (*swing == climate::CLIMATE_SWING_VERTICAL && this->swing_mode == climate::CLIMATE_SWING_OFF))) {
      this->swing_ = true;
    } else {
      auto preset = call.get_preset();
      if (preset.has_value() &&
          ((*preset == climate::CLIMATE_PRESET_NONE && this->preset == climate::CLIMATE_PRESET_BOOST) ||
           (*preset == climate::CLIMATE_PRESET_BOOST && this->preset == climate::CLIMATE_PRESET_NONE))) {
        this->boost_ = true;
      }
    }
  }
  climate_ir::ClimateIR::control(call);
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
  if (this->sensor_ == nullptr)
    return;
  this->sensor_->add_on_state_callback([this](float state) {
    if (std::isnan(state))
      return;
    this->have_room_ = true;
    this->last_room_ms_ = millis();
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
                "  Follow Me timeout: %" PRIu32 " ms",
                MIDEA_TEMPC_MIN, MIDEA_TEMPC_MAX, this->sensor_ != nullptr ? "from sensor" : "off",
                this->follow_me_interval_, this->follow_me_min_interval_, this->follow_me_timeout_);
}

float YankeeMideaIR::transmitted_target() const {
  // Run the target through the same encoding transmit_state() uses, so the
  // offset always matches what the unit was really told.
  ControlData data;
  data.set_fahrenheit(this->fahrenheit_);
  data.set_temp(this->target_temperature);
  return data.get_temp();
}

bool YankeeMideaIR::follow_me_ready_() const {
  if (this->sensor_ == nullptr || !this->have_room_ || std::isnan(this->sensor_->state))
    return false;
  if (millis() - this->last_room_ms_ >= this->follow_me_timeout_)
    return false;
#ifdef USE_API
  // The sensor comes from Home Assistant; without a live connection its value
  // can't be trusted to be current.
  if (api::global_api_server == nullptr || !api::global_api_server->is_connected(true))
    return false;
#endif
  return true;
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

void YankeeMideaIR::send_follow_me_() {
  if (!this->follow_me_ready_()) {
    if (this->follow_me_active_) {
      ESP_LOGW(TAG, "Follow Me stopped (room temperature stale or Home Assistant disconnected); "
                    "unit falls back to its own sensor and holds %.1fC",
               this->transmitted_target());
      this->follow_me_active_ = false;
    }
    return;
  }
  const float room = this->sensor_->state;
  const float offset = this->follow_me_offset();
  // FollowMeData carries whole degrees C, 0-37.
  const int temp = static_cast<int>(esphome::clamp<long>(lroundf(room + offset), 0, 37));
  FollowMeData data(static_cast<uint8_t>(temp));
  this->transmit_(data);
  this->sent_follow_me_ = true;
  this->last_follow_me_ms_ = millis();
  if (!this->follow_me_active_ || temp != this->last_follow_me_temp_) {
    ESP_LOGD(TAG, "Follow Me %dC (room %.1fC %+.1fC offset; target %.1fC, unit told %.1fC)", temp, room, offset,
             this->target_temperature, this->transmitted_target());
  } else {
    ESP_LOGV(TAG, "Follow Me %dC (keepalive)", temp);
  }
  this->follow_me_active_ = true;
  this->last_follow_me_temp_ = temp;
}

}  // namespace esphome::yankee_midea_ir
