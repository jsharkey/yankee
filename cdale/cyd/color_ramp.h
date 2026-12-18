#pragma once
// Smooth colours for the panel's status text, as 0xRRGGBB for lv_color_hex().
// color_ramp() blends linearly in RGB between stops (value, colour), given in
// rising order of value; below the first stop and above the last it holds the
// end colour. The palette is Material Design's, at 500 unless noted.
#include <cmath>
#include <cstddef>
#include <cstdint>

static constexpr uint32_t MD_RED_500 = 0xF44336;
static constexpr uint32_t MD_YELLOW_500 = 0xFFEB3B;
static constexpr uint32_t MD_GREEN_500 = 0x4CAF50;
static constexpr uint32_t MD_BLUE_500 = 0x2196F3;
static constexpr uint32_t MD_GREY_500 = 0x9E9E9E;

struct RampStop {
  float at;
  uint32_t rgb;
};

template <size_t N>
inline uint32_t color_ramp(float v, const RampStop (&s)[N]) {
  if (std::isnan(v)) return MD_GREY_500;
  if (v <= s[0].at) return s[0].rgb;
  for (size_t i = 1; i < N; i++) {
    if (v >= s[i].at) continue;
    const float t = (v - s[i - 1].at) / (s[i].at - s[i - 1].at);
    uint32_t out = 0;
    for (int sh = 0; sh <= 16; sh += 8) {
      const float a = (s[i - 1].rgb >> sh) & 0xFF, b = (s[i].rgb >> sh) & 0xFF;
      out |= (uint32_t) lroundf(a + (b - a) * t) << sh;
    }
    return out;
  }
  return s[N - 1].rgb;
}
