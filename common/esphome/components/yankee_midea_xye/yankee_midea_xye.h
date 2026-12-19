#pragma once

// Read-only Midea XYE poller. See __init__.py for the overview and credits.

#include "esphome/components/binary_sensor/binary_sensor.h"
#include "esphome/components/sensor/sensor.h"
#include "esphome/components/text_sensor/text_sensor.h"
#include "esphome/components/uart/uart.h"
#include "esphome/core/component.h"

#include <vector>

namespace esphome::yankee_midea_xye {

// Orders must match SENSORS / TEXT_SENSORS / BINARY_SENSORS in __init__.py.
enum SensorField : uint8_t {
  S_SETPOINT,
  S_T1,
  S_T2A,
  S_T2B,
  S_T3,
  S_OUTDOOR,
  S_DISCHARGE,
  S_CURRENT,
  S_COMPRESSOR_FREQ,
  S_INDOOR_FAN_PWM,
  S_INDOOR_FAN_TACH,
  S_EXV,
  S_STATIC_PRESSURE,
  S_ERROR_FLAGS,
  S_PROTECT_FLAGS,
  S_CCM_FLAGS,
  S_COUNT,
};
enum TextField : uint8_t { T_MODE, T_FAN, T_RAW_C0, T_RAW_C4, T_COUNT };
enum BinaryField : uint8_t { B_ONLINE, B_COMPRESSOR, B_DEFROST, B_COUNT };

static constexpr uint8_t CMD_QUERY = 0xC0;
static constexpr uint8_t CMD_QUERY_EXTENDED = 0xC4;
static constexpr size_t TX_LEN = 16;
static constexpr size_t RX_LEN = 32;

struct XyeUnit {
  uint8_t address;
  sensor::Sensor *sensors[S_COUNT]{};
  text_sensor::TextSensor *texts[T_COUNT]{};
  binary_sensor::BinarySensor *binaries[B_COUNT]{};
  bool c0_ok{false};
};

class YankeeMideaXye : public PollingComponent, public uart::UARTDevice {
 public:
  void setup() override;
  void update() override;
  void dump_config() override;
  float get_setup_priority() const override { return setup_priority::DATA; }

  void set_response_timeout(uint32_t ms) { this->response_timeout_ = ms; }
  void add_unit(uint8_t address) { this->units_.push_back(XyeUnit{address}); }
  void set_sensor(size_t unit, uint8_t field, sensor::Sensor *s) { this->units_[unit].sensors[field] = s; }
  void set_text_sensor(size_t unit, uint8_t field, text_sensor::TextSensor *s) {
    this->units_[unit].texts[field] = s;
  }
  void set_binary_sensor(size_t unit, uint8_t field, binary_sensor::BinarySensor *s) {
    this->units_[unit].binaries[field] = s;
  }

 protected:
  void send_query_(size_t unit, uint8_t cmd);
  void read_reply_(size_t unit, uint8_t cmd);
  void next_(size_t unit, uint8_t cmd);
  const uint8_t *find_frame_(const uint8_t *buf, size_t len, uint8_t cmd, uint8_t address) const;
  void parse_c0_(XyeUnit &u, const uint8_t *f);
  void parse_c4_(XyeUnit &u, const uint8_t *f);
  void drain_();

  std::vector<XyeUnit> units_;
  uint32_t response_timeout_{200};
  bool busy_{false};
};

}  // namespace esphome::yankee_midea_xye
