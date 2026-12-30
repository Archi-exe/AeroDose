#ifndef MATTER_ADAPTER_H
#define MATTER_ADAPTER_H

// ============================================================================
//  AeroChip Native Matter-over-Wi-Fi Adapter (Compile-time stub in Wokwi!)
//
//  Classic ESP32 DevKit V1 supports Matter over Wi-Fi (NOT Thread — Thread
//  requires ESP32-C6 / ESP32-H2) using ESP-IDF + `esp-matter`.
//
//  Wokwi does NOT simulate BLE commissioning or Matter fabrics, so
//  ENABLE_MATTER defaults to 0 here. Use the Node.js Matter Bridge in
//  `matter/bridge.mjs` to commission simulated AeroChips today!
//
//  Cluster mapping mirrors `server/matter_bridge.py`:
//    - BridgedDeviceBasicInformation (0x0039)
//    - OnOff                         (0x0006) -> `logging_enabled` ONLY
//    - Vendor LPG Mass Cluster   (0xFFF1FC01) -> mass/tare/burn/ETA/is_simulated
// ============================================================================

#include <Arduino.h>
#include "types.h"

void matterInit();
bool matterIsCommissioned();
void matterPublishReading(const Reading& r, bool loggingEnabled);

#endif // MATTER_ADAPTER_H
