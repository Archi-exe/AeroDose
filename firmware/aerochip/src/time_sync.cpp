/**
 * @file time_sync.cpp
 * @brief Non-blocking NTP clock sync (UTC internal) and ISO-8601 UTC/IST formatters.
 *
 * All timestamps stored internally on the AeroChip remain UTC epoch seconds;
 * IST (+05:30) formatting is strictly for readable payloads and Serial logs.
 */

#include "time_sync.h"
#include "config.h"
#include "storage_pack.h"
#include <time.h>

static bool          g_configured = false;
static bool          g_synced     = false;
static unsigned long g_lastSyncMs = 0;

void timeSyncInit() {
  // Use UTC internally (offset=0, dst=0). Timezones are a display concern!
  g_configured = false;
  g_synced     = false;
  g_lastSyncMs = 0;
}

void timeSyncPoll(bool wifiConnected) {
  if (!wifiConnected) return;

  unsigned long nowMs = millis();
  // While unsynced, retry NTP every 60 s. Once synced, resync hourly.
  unsigned long interval = g_synced ? NTP_RESYNC_MS : 60000UL;
  if (!g_configured || (nowMs - g_lastSyncMs >= interval)) {
    configTime(0, 0, NTP_SERVER_1, NTP_SERVER_2);
    g_configured = true;
    g_lastSyncMs = nowMs;
    Serial.println("[TIME] Checking NTP sync (UTC internal, IST display)...");
  }

  time_t now = time(nullptr);
  // Guard against (time_t)-1 cast wrapping to 0xFFFFFFFF >= EPOCH_2026_UTC
  bool valid = (now >= (time_t)EPOCH_2026_UTC);
  if (valid && !g_synced) {
    g_synced = true;
    g_lastSyncMs = nowMs;
    Serial.println("[TIME] NTP synced! IST=" + timeFormatIsoIst((uint32_t)now, true) +
                   " | UTC=" + timeFormatIsoUtc((uint32_t)now, true));
  }
}

bool timeIsSynced() {
  time_t now = time(nullptr);
  g_synced = (now >= (time_t)EPOCH_2026_UTC);
  return g_synced;
}

uint32_t timeGetTimestamp(bool& outSynced) {
  time_t now = time(nullptr);
  if (now >= (time_t)EPOCH_2026_UTC) {
    outSynced = true;
    return (uint32_t)now;
  }
  // Honest fallback: never pretend uptime is a real date!
  outSynced = false;
  return (uint32_t)(millis() / 1000UL);
}

String timeFormatIsoUtc(uint32_t ts, bool synced) {
  if (!synced) {
    return "UNSYNCED_" + String(ts) + "s";
  }
  time_t raw = (time_t)ts;
  struct tm utcTm;
  gmtime_r(&raw, &utcTm);
  char buf[28];
  strftime(buf, sizeof(buf), "%Y-%m-%dT%H:%M:%SZ", &utcTm);
  return String(buf);
}

String timeFormatIsoIst(uint32_t ts, bool synced) {
  if (!synced) {
    return "UNSYNCED_" + String(ts) + "s";
  }
  time_t ist = (time_t)(ts + IST_OFFSET_S);
  struct tm istTm;
  gmtime_r(&ist, &istTm);
  char buf[30];
  strftime(buf, sizeof(buf), "%Y-%m-%dT%H:%M:%S", &istTm);
  return String(buf) + String(TIMEZONE_SUFFIX);
}
