#ifndef TIME_SYNC_H
#define TIME_SYNC_H

#include <Arduino.h>
#include <stdint.h>

// ============================================================================
//  Time module: syncs UTC via NTP when Wi-Fi is up, falls back cleanly to
//  monotonic uptime seconds when offline (never fakes a wall-clock date!).
// ============================================================================

void timeSyncInit();
void timeSyncPoll(bool wifiConnected);   // Call periodically in loop()
bool timeIsSynced();

// Returns real UTC unix epoch if synced, else seconds since boot.
uint32_t timeGetTimestamp(bool& outSynced);

// Formats a unix timestamp (or uptime seconds) into ISO-8601 UTC or UNSYNCED_<n>s.
String timeFormatIsoUtc(uint32_t ts, bool synced);
String timeFormatIsoIst(uint32_t ts, bool synced);

#endif // TIME_SYNC_H
