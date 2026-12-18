#pragma once
// Smooth red -> yellow -> green colour for the panel's status text, as 0xRRGGBB
// for lv_color_hex(). red_at, yellow_at and green_at are the values that get
// pure red, yellow and green; in between the colour is blended linearly in RGB
// (red -> orange -> yellow keeps red at full, yellow -> lime -> green keeps green
// at full, so it never goes dark or muddy), and outside them it holds the end
// colour. The anchors may run either way (green_at below red_at for a value
// where lower is better). Give red_at == yellow_at for a yellow -> green ramp.
#include <cmath>
#include <cstdint>

inline uint32_t ryg_ramp(float v, float red_at, float yellow_at, float green_at) {
  if (std::isnan(v)) return 0x888888;
  const bool up = green_at >= red_at;
  auto past = [up](float a, float b) { return up ? a >= b : a <= b; };
  uint32_t r = 255, g = 255;
  if (past(v, green_at)) {
    r = 0;
  } else if (past(v, yellow_at)) {
    // yellow -> green: red fades out
    const float t = (v - yellow_at) / (green_at - yellow_at);
    r = (uint32_t) lroundf(255.0f * (1.0f - t));
  } else if (past(v, red_at) && yellow_at != red_at) {
    // red -> yellow: green fades in
    const float t = (v - red_at) / (yellow_at - red_at);
    g = (uint32_t) lroundf(255.0f * t);
  } else {
    g = 0;
  }
  return (r << 16) | (g << 8);
}
