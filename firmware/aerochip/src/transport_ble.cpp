#include "transport_ble.h"
#include "config.h"

// ============================================================================
//  When ENABLE_BLE_FALLBACK == 0 (Wokwi), all functions compile to safe no-ops
//  returning TRANSPORT_DISABLED so the fallback chain cleanly drops straight
//  into the 10-byte flash ring buffer.
//
//  Real-hardware upgrade path (Phase 2):
//    1. Install "NimBLE-Arduino" (~100 KB less RAM than classic BLEDevice!)
//    2. Create a custom GATT Service + NOTIFY Characteristic (AeroDose telemetry)
//       carrying the EXACT same 10-byte PackedRecord from storage_pack.h!
//       (Using the 10-byte binary packet over BLE also avoids MTU splitting!)
//    3. Phone app subscribes to notifications, unpacks (or relays base64),
//       and POSTs to /api/v1/measurements/batch with transport="ble_bridge".
// ============================================================================

#if ENABLE_BLE_FALLBACK
  // #include <NimBLEDevice.h>
  // Placeholder: add NimBLE GATT server init & notify here on real ESP32.
#endif

void bleInit() {
#if ENABLE_BLE_FALLBACK
  Serial.println("[BLE] Placeholder enabled — wire up NimBLE GATT server on real ESP32.");
#else
  Serial.println("[BLE] Disabled (ENABLE_BLE_FALLBACK=0; Wokwi does not simulate BLE).");
#endif
}

bool bleIsAvailable() {
#if ENABLE_BLE_FALLBACK
  return false; // Return (pServer->getConnectedCount() > 0) once NimBLE is wired
#else
  return false;
#endif
}

TransportStatus bleSendSingle(const Reading& r, uint32_t queueDepth) {
  (void)r;
  (void)queueDepth;
#if ENABLE_BLE_FALLBACK
  return TRANSPORT_UNAVAILABLE;
#else
  return TRANSPORT_DISABLED;
#endif
}
