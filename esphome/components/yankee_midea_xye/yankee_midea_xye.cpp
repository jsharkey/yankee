#include "yankee_midea_xye.h"

#include "esphome/core/helpers.h"
#include "esphome/core/log.h"

#include <cmath>
#include <cstdio>

namespace esphome::yankee_midea_xye {

static const char *const TAG = "yankee_midea_xye";

// The master (us) uses node id 0; units answer with their own address in [4].
static constexpr uint8_t MASTER_ID = 0x00;
static constexpr uint8_t PREAMBLE = 0xAA;
static constexpr uint8_t PROLOGUE = 0x55;
// Pause between frames so a unit's reply never overlaps our next request.
static constexpr uint32_t INTER_FRAME_GAP_MS = 100;

// CRC: 0xFF minus the low byte of the sum of every byte except the CRC slot
// (second to last), preamble and prologue included.
static uint8_t crc(const uint8_t *data, size_t len) {
  uint32_t sum = 0;
  for (size_t i = 0; i < len; i++) {
    if (i != len - 2)
      sum += data[i];
  }
  return 0xFF - (sum & 0xFF);
}

// Temperatures: (raw - 0x28) / 2 C. 0x00 and 0xFF mean no sensor / no data.
static float temp(uint8_t raw) {
  if (raw == 0xFF || raw == 0x00)
    return NAN;
  return (static_cast<int>(raw) - 0x28) / 2.0f;
}

static float byte_or_nan(uint8_t raw) { return raw == 0xFF ? NAN : static_cast<float>(raw); }

static void mode_name(char *out, size_t n, uint8_t m) {
  const char *name;
  switch (m) {
    case 0x00:
      name = "off";
      break;
    case 0x80:
    case 0x91:
      name = "auto";
      break;
    case 0x81:
      name = "fan_only";
      break;
    case 0x82:
      name = "dry";
      break;
    case 0x84:
      name = "heat";
      break;
    case 0x88:
      name = "cool";
      break;
    default:
      snprintf(out, n, "unknown 0x%02X", m);
      return;
  }
  snprintf(out, n, "%s", name);
}

// Bit 7 = auto; low nibble = speed the fan is running at.
static void fan_name(char *out, size_t n, uint8_t f) {
  const char *speed;
  switch (f & 0x0F) {
    case 0x00:
      speed = "off";
      break;
    case 0x01:
      speed = "high";
      break;
    case 0x02:
      speed = "medium";
      break;
    case 0x03:
    case 0x04:
      speed = "low";
      break;
    default:
      snprintf(out, n, "unknown 0x%02X", f);
      return;
  }
  if (!(f & 0x80))
    snprintf(out, n, "%s", speed);
  else if (f & 0x0F)
    snprintf(out, n, "auto (%s)", speed);
  else
    snprintf(out, n, "auto");
}

static void pub(sensor::Sensor *s, float v) {
  if (s != nullptr)
    s->publish_state(v);
}
static void pub(text_sensor::TextSensor *s, const char *v) {
  if (s != nullptr)
    s->publish_state(v);
}
static void pub(binary_sensor::BinarySensor *s, bool v) {
  if (s != nullptr)
    s->publish_state(v);
}

void YankeeMideaXye::setup() {
  // Nothing to report until the first poll answers.
  for (auto &u : this->units_)
    pub(u.binaries[B_ONLINE], false);
}

void YankeeMideaXye::dump_config() {
  ESP_LOGCONFIG(TAG, "Midea XYE poller (read-only):");
  ESP_LOGCONFIG(TAG, "  Response timeout: %ums", (unsigned) this->response_timeout_);
  LOG_UPDATE_INTERVAL(this);
  for (auto &u : this->units_)
    ESP_LOGCONFIG(TAG, "  Unit address: 0x%02X", u.address);
}

void YankeeMideaXye::update() {
  if (this->busy_ || this->units_.empty()) {
    ESP_LOGW(TAG, "Previous poll still running; skipping");
    return;
  }
  this->busy_ = true;
  this->send_query_(0, CMD_QUERY);
}

void YankeeMideaXye::drain_() {
  uint8_t b;
  while (this->available() > 0)
    this->read_byte(&b);
}

void YankeeMideaXye::send_query_(size_t unit, uint8_t cmd) {
  uint8_t f[TX_LEN] = {0};
  f[0] = PREAMBLE;
  f[1] = cmd;
  f[2] = this->units_[unit].address;  // destination
  f[3] = MASTER_ID;                   // source
  // Older docs put 0x80 ("from master") here; HomeOps sends 0x00, which is
  // what units have been seen to answer, so we do the same.
  f[4] = 0x00;
  f[5] = MASTER_ID;
  f[13] = 0xFF - cmd;
  f[15] = PROLOGUE;
  f[14] = crc(f, TX_LEN);

  this->drain_();  // drop line noise, echoes and anything late from a previous unit
  this->write_array(f, TX_LEN);
  this->flush();
  this->set_timeout("xye_reply", this->response_timeout_, [this, unit, cmd]() { this->read_reply_(unit, cmd); });
}

const uint8_t *YankeeMideaXye::find_frame_(const uint8_t *buf, size_t len, uint8_t cmd, uint8_t address) const {
  // Scan rather than assume the reply starts at byte 0: an auto-direction
  // RS-485 board can echo our own request back first.
  for (size_t i = 0; i + RX_LEN <= len; i++) {
    const uint8_t *f = buf + i;
    if (f[0] != PREAMBLE || f[RX_LEN - 1] != PROLOGUE || f[1] != cmd)
      continue;
    if ((f[2] & 0x7F) != MASTER_ID)  // to master; some units set bit 7 as a reply marker
      continue;
    if (f[4] != address)  // must come from the unit we asked
      continue;
    if (f[RX_LEN - 2] != crc(f, RX_LEN))
      continue;
    return f;
  }
  return nullptr;
}

void YankeeMideaXye::read_reply_(size_t unit, uint8_t cmd) {
  XyeUnit &u = this->units_[unit];
  uint8_t buf[RX_LEN * 3];
  size_t len = 0;
  while (this->available() > 0 && len < sizeof(buf))
    this->read_byte(&buf[len++]);

  const uint8_t *f = this->find_frame_(buf, len, cmd, u.address);
  if (f == nullptr) {
    char hex[format_hex_pretty_size(sizeof(buf))];
    format_hex_pretty_to(hex, buf, len, ' ');
    ESP_LOGW(TAG, "Unit 0x%02X: no valid 0x%02X reply (%u bytes: %s)", u.address, cmd, (unsigned) len, hex);
  } else {
    char hex[format_hex_pretty_size(RX_LEN)];
    format_hex_pretty_to(hex, f, RX_LEN, ' ');
    ESP_LOGD(TAG, "Unit 0x%02X 0x%02X: %s", u.address, cmd, hex);
    if (cmd == CMD_QUERY) {
      pub(u.texts[T_RAW_C0], hex);
      this->parse_c0_(u, f);
    } else {
      pub(u.texts[T_RAW_C4], hex);
      this->parse_c4_(u, f);
    }
  }
  if (cmd == CMD_QUERY) {
    u.c0_ok = f != nullptr;
    pub(u.binaries[B_ONLINE], u.c0_ok);
  }
  this->next_(unit, cmd);
}

void YankeeMideaXye::next_(size_t unit, uint8_t cmd) {
  // C0 then C4 for each unit; skip C4 if the unit didn't answer C0.
  if (cmd == CMD_QUERY && this->units_[unit].c0_ok) {
    this->set_timeout("xye_next", INTER_FRAME_GAP_MS, [this, unit]() { this->send_query_(unit, CMD_QUERY_EXTENDED); });
  } else if (unit + 1 < this->units_.size()) {
    this->set_timeout("xye_next", INTER_FRAME_GAP_MS, [this, unit]() { this->send_query_(unit + 1, CMD_QUERY); });
  } else {
    this->busy_ = false;
  }
}

void YankeeMideaXye::parse_c0_(XyeUnit &u, const uint8_t *f) {
  char text[24];
  mode_name(text, sizeof(text), f[8]);
  pub(u.texts[T_MODE], text);
  fan_name(text, sizeof(text), f[9]);
  pub(u.texts[T_FAN], text);
  uint8_t sp = f[10] & 0xBF;  // Celsius; bit 6 is a status flag
  pub(u.sensors[S_SETPOINT], (f[10] == 0xFF || sp == 0) ? NAN : static_cast<float>(sp));
  pub(u.sensors[S_T1], temp(f[11]));
  pub(u.sensors[S_T2A], temp(f[12]));
  pub(u.sensors[S_T2B], temp(f[13]));
  pub(u.sensors[S_T3], temp(f[14]));
  pub(u.sensors[S_CURRENT], byte_or_nan(f[15]));
  pub(u.binaries[B_COMPRESSOR], (f[19] & 0x01) != 0);
  uint16_t err = f[22] | (f[23] << 8);
  uint16_t prot = f[24] | (f[25] << 8);
  pub(u.sensors[S_ERROR_FLAGS], err);
  pub(u.sensors[S_PROTECT_FLAGS], prot);
  pub(u.sensors[S_CCM_FLAGS], f[26]);
  pub(u.binaries[B_DEFROST], (prot & 0x0002) != 0);
}

void YankeeMideaXye::parse_c4_(XyeUnit &u, const uint8_t *f) {
  const uint8_t *d = f + 6;  // payload offsets below follow the reference docs
  pub(u.sensors[S_INDOOR_FAN_PWM], d[0]);
  pub(u.sensors[S_INDOOR_FAN_TACH], d[1]);
  pub(u.sensors[S_DISCHARGE], temp(d[7]));
  pub(u.sensors[S_EXV], d[8]);
  pub(u.sensors[S_COMPRESSOR_FREQ], (d[13] << 8) | d[14]);
  pub(u.sensors[S_OUTDOOR], temp(d[15]));
  pub(u.sensors[S_STATIC_PRESSURE], d[18] & 0x0F);
}

}  // namespace esphome::yankee_midea_xye
