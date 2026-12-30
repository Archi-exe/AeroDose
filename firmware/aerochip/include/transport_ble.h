#ifndef TRANSPORT_BLE_H
#define TRANSPORT_BLE_H

#include <Arduino.h>
#include "types.h"

// ============================================================================
//  Transport 2 (STUB FOR WOKWI): BLE fallback -> phone app -> AeroDose server.
//
//  Wokwi does NOT simulate ESP32 Bluetooth/BLE radio hardware, so calling
//  BLEDevice::init() or NimBLEDevice::init() fails or hangs in Wokwi.
//  Keeping this exact interface lets the rest of AeroChip call the fallback
//  chain cleanly today:
//     Wi-Fi  -->  BLE (if enabled & phone connected)  -->  10-byte Flash Queue
//
//  When you move to a real ESP32 board, set ENABLE_BLE_FALLBACK = 1 in config.h
//  and implement the GATT characteristic inside transport_ble.cpp (NimBLE).
// ============================================================================

void bleInit();
bool bleIsAvailable();
TransportStatus bleSendSingle(const Reading& r, uint32_t queueDepth);

#endif // TRANSPORT_BLE_H
