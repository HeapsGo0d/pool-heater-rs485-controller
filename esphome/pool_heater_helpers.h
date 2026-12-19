#pragma once

#include <cmath>
#include <cstdint>
#include <cstdio>
#include <string>

namespace pool_heater {

// ESPHome has already decoded S_WORD when this filter runs.
inline float temperature_c(float raw) {
  return raw == -1.0f ? NAN : raw * 0.1f;
}

inline float temperature_rise(float inlet, float outlet) {
  return std::isfinite(inlet) && std::isfinite(outlet) ? outlet - inlet : NAN;
}

// One text publication keeps the value and successful-read identity atomic.
inline std::string readback_json(const std::string &boot, uint32_t &sequence, float value) {
  if (++sequence == 0) ++sequence;
  char number[32];
  if (std::isfinite(value)) {
    snprintf(number, sizeof(number), "%.1f", value);
  } else {
    snprintf(number, sizeof(number), "null");
  }
  char record[128];
  snprintf(record, sizeof(record), "{\"boot\":\"%s\",\"sequence\":%lu,\"value\":%s}",
           boot.c_str(), static_cast<unsigned long>(sequence), number);
  return record;
}

}  // namespace pool_heater
