/**
 * @file matter_adapter.cpp
 * @brief Compile-time stub for native ESP32 Matter-over-Wi-Fi (`esp-matter`).
 *
 * When migrating from Arduino+Wokwi to ESP-IDF + `esp-matter` on physical
 * ESP32 hardware, set ENABLE_MATTER=1 in `config.h` and wire:
 *   1. `esp_matter::node::create(...)` + QR commissioning (BLE + Wi-Fi).
 *   2. Standard `OnOff` attribute -> `identitySetLoggingEnabled(...)`.
 *   3. Vendor cluster `0xFFF1FC01` attributes -> mass/quality/is_simulated.
 */

#include "matter_adapter.h"
#include "config.h"

#ifndef ENABLE_MATTER
#define ENABLE_MATTER 0
#endif

void matterInit() {
#if ENABLE_MATTER
  Serial.println("[MATTER] Native esp-matter build required (ESP-IDF on real ESP32).");
#else
  Serial.println("[MATTER] Disabled (ENABLE_MATTER=0; use `matter/bridge.mjs` for local Matter testing).");
#endif
}

bool matterIsCommissioned() {
#if ENABLE_MATTER
  return false; // Replace with chip::Server::GetInstance().GetFabricTable().FabricCount() > 0
#else
  return false;
#endif
}

void matterPublishReading(const Reading& /*r*/, bool /*loggingEnabled*/) {
#if ENABLE_MATTER
  // Push gross_mass_g, quality, is_simulated to vendor cluster 0xFFF1FC01 attributes.
#endif
}
