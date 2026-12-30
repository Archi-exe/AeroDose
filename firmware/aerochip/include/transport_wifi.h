#ifndef TRANSPORT_WIFI_H
#define TRANSPORT_WIFI_H

#include <Arduino.h>
#include "types.h"

// ============================================================================
//  Transport 1: Wi-Fi + HTTP/HTTPS JSON uploader (single + batch replay).
//  Uses non-blocking exponential backoff for reconnect attempts so it never
//  hammers WiFi.reconnect() while an association is already in progress.
// ============================================================================

void wifiInit();
void wifiPoll(bool simulateOutage);
bool wifiIsConnected();
int8_t wifiGetRssi(); // Returns -1..-127 dBm when connected, else 0

TransportStatus wifiSendSingle(const Reading& r, uint32_t queueDepth, uint32_t droppedCount);
TransportStatus wifiSendBatch(const Reading* batch, uint8_t count,
                              uint32_t queueDepthAfter, uint32_t droppedCount);
TransportStatus wifiPingServer(); // Lightweight two-way heartbeat while paused

#endif // TRANSPORT_WIFI_H
