#include "../esphome/pool_heater_helpers.h"

#include <cassert>
#include <iostream>
#include <limits>

int main() {
  using namespace pool_heater;
  assert(std::isnan(temperature_c(-1.0f)));  // signed 0xFFFF failure marker
  assert(std::fabs(temperature_c(345.0f) - 34.5f) < 0.001f);
  assert(std::fabs(temperature_c(-20.0f) + 2.0f) < 0.001f);  // real sub-zero reading
  assert(temperature_c(0.0f) == 0.0f);
  assert(std::isnan(temperature_c(NAN)));
  assert(std::fabs(temperature_rise(30.0f, 32.1f) - 2.1f) < 0.001f);
  assert(std::isnan(temperature_rise(temperature_c(-1.0f), 32.1f)));
  assert(std::isnan(temperature_rise(30.0f, temperature_c(-1.0f))));
  assert(std::isnan(temperature_rise(30.0f, std::numeric_limits<float>::infinity())));
  assert(temperature_rise(30.0f, 31.0f) == 1.0f);  // recovers after an invalid reading

  uint32_t sequence = 0;
  const std::string boot = "0123456789abcdef";
  assert(readback_json(boot, sequence, 30.0f) ==
         "{\"boot\":\"0123456789abcdef\",\"sequence\":1,\"value\":30.0}");
  assert(readback_json(boot, sequence, 30.0f) ==
         "{\"boot\":\"0123456789abcdef\",\"sequence\":2,\"value\":30.0}");
  assert(readback_json(boot, sequence, NAN).find("\"value\":null") != std::string::npos);
  sequence = UINT32_MAX;
  assert(readback_json(boot, sequence, 1.0f).find("\"sequence\":1") != std::string::npos);
  std::cout << "Firmware helper regression checks passed\n";
}
