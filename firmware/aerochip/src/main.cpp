// ============================================================================
//  AeroChip (ESP32 DevKit V1) — Modular Networking Prototype
//
//  Implements:
//    1) Wi-Fi HTTPS/HTTP JSON upload (live single + batch replay)
//    2) BLE fallback hook (stubbed cleanly — Wokwi does not emulate BLE)
//    3) 10-byte bit-packed binary ring buffer in LittleFS flash with CRC-8
//
//  Open Serial Monitor (115200 baud) and type 'h' for interactive test commands!
// ============================================================================

#include <Arduino.h>
#include "config.h"
#include "types.h"
#include "device_identity.h"
#include "sensor_hx711.h"
#include "time_sync.h"
#include "storage_pack.h"
#include "storage_queue.h"
#include "transport_wifi.h"
#include "transport_ble.h"

static uint32_t      g_bootCount     = 0;
static bool          g_simOutage     = false;
static unsigned long g_lastSampleMs  = 0;
static unsigned long g_lastBtnMs     = 0;
static bool          g_lastBtnState  = HIGH;
static unsigned long g_ledBlinkUntil = 0;
static uint8_t       g_ledMode       = 0; // 0=online, 1=offline, 2=error flash

static void printHelp() {
  Serial.println("\n===== AeroChip Serial Commands =====");
  Serial.println("  s : Print status & compression stats");
  Serial.println("  i : Print aerochip_id, key & QR pairing link");
  Serial.println("  o : Toggle simulated Wi-Fi outage (forces fallback -> flash!)");
  Serial.println("  b : Pack & buffer a fake 24.82 kg test record (+ hex dump!)");
  Serial.println("  d : Dump up to 10 packed records from /ring.bin");
  Serial.println("  f : Flush offline queue to server NOW (batch POST)");
  Serial.println("  t : Tare scale manually");
  Serial.println("  r : Soft-restart ESP32 (test boot_count & ring persistence)");
  Serial.println("  c : Clear offline queue");
  Serial.println("  h : Show this menu");
  Serial.println("====================================\n");
}

static void printStatus() {
  QueueStats st = queueGetStats();
  bool synced = false;
  uint32_t ts = timeGetTimestamp(synced);

  float rawCsvBytes  = (float)st.count * 32.0f;
  float rawJsonBytes = (float)st.count * 310.0f;
  float packedBytes  = (float)st.count * (float)PACKED_RECORD_SIZE;

  Serial.println("\n--- AeroChip Status ---");
  Serial.println("AeroChip    : " + String(identityGetName()) + " (" + String(identityGetId()) + ")");
  Serial.println("Cylinder    : " + String(identityGetCylinderName()) + " | Key Set: " + String(identityHasKey() ? "YES" : "NO"));
  Serial.println("Firmware    : " + String(FW_VERSION) + " | Boot #" + String(g_bootCount) +
                 " | Sim=" + String(IS_SIMULATED ? 1 : 0));
  Serial.println("Wi-Fi       : " + String(g_simOutage ? "SIMULATED OUTAGE" : (wifiIsConnected() ? "CONNECTED" : "DISCONNECTED")) +
                 " | RSSI=" + String(wifiGetRssi()) + " dBm");
  Serial.println("BLE Bridge  : " + String(bleIsAvailable() ? "CONNECTED" : "DISABLED/UNAVAILABLE"));
  Serial.println("Time (IST)  : " + timeFormatIsoIst(ts, synced) + " (synced=" + String(synced ? 1 : 0) + ")");
  Serial.println("Queue       : " + String(st.count) + " / " + String(st.capacity) +
                 " records | file=" + String(st.file_bytes) + " B | dropped=" + String(st.dropped_count));
  Serial.println("Next Seq    : " + String(st.next_seq));
  if (st.count > 0) {
    Serial.println("Space Saved : " + String(packedBytes, 0) + " B packed vs ~" +
                   String(rawCsvBytes, 0) + " B CSV (3.2x) vs ~" +
                   String(rawJsonBytes, 0) + " B JSON (31x)");
  }
  Serial.println("-----------------------\n");
}

// Replays buffered 10-byte records in HTTP batches (keeps loop responsive!)
static void flushQueue() {
  if (!wifiIsConnected()) return;

  for (uint8_t round = 0; round < MAX_FLUSH_BATCHES_PER_TICK; round++) {
    QueueStats st = queueGetStats();
    if (st.count == 0) return;

    Reading batch[FLUSH_BATCH_SIZE];
    uint32_t slotsScanned = 0;
    uint32_t good = queuePeekBatch(batch, FLUSH_BATCH_SIZE, slotsScanned);

    if (slotsScanned == 0) return;
    if (good == 0) {
      // All scanned slots were CRC-corrupted; drop them so queue can't wedge!
      queuePopCount(slotsScanned);
      continue;
    }

    uint32_t depthAfter = (st.count > slotsScanned) ? (st.count - slotsScanned) : 0;
    TransportStatus res = wifiSendBatch(batch, (uint8_t)good, depthAfter, st.dropped_count);
    if (res == TRANSPORT_OK) {
      queuePopCount(slotsScanned);
      Serial.println("[FLUSH] Uploaded batch of " + String(good) +
                     " replayed records (remaining=" + String(depthAfter) + ").");
    } else {
      Serial.println("[FLUSH] Batch upload failed; keeping records safely in flash.");
      g_ledMode = 2;
      g_ledBlinkUntil = millis() + 600;
      return;
    }
  }
}

// Fallback chain: 1) Wi-Fi -> 2) BLE bridge -> 3) 10-byte flash ring buffer
static void publishReading(Reading& r) {
  r.seq = queueNextSeq();

  if (wifiIsConnected()) {
    // Replay oldest backlog first so CSV stays roughly chronological
    flushQueue();

    QueueStats st = queueGetStats();
    TransportStatus res = wifiSendSingle(r, st.count, st.dropped_count);
    if (res == TRANSPORT_OK) {
      Serial.println("[LIVE] Sent seq=" + String(r.seq) +
                     " | " + timeFormatIsoIst(r.unix_ts, r.time_synced) +
                     " | " + String(r.gross_mass_kg, 2) + " kg" +
                     " | " + String(qualityToString(r.quality)));
      g_ledMode = 0;
      g_ledBlinkUntil = millis() + 120;
      return;
    }
    Serial.println("[LIVE] Wi-Fi send failed -> trying BLE fallback...");
  }

  // Fallback 2: BLE phone bridge (disabled in Wokwi, ready for real hardware)
  QueueStats st = queueGetStats();
  TransportStatus bleRes = bleSendSingle(r, st.count);
  if (bleRes == TRANSPORT_OK) {
    Serial.println("[BLE] Sent seq=" + String(r.seq) + " via phone bridge.");
    return;
  }

  // Fallback 3: 10-byte bit-packed ring buffer in flash!
  uint8_t preview[PACKED_RECORD_SIZE];
  packRecord(r, preview);
  if (queuePush(r)) {
    printPackedDebug(preview, r);
    g_ledMode = 1;
  } else {
    Serial.println("[QUEUE] ERROR: flash buffering failed for seq=" + String(r.seq));
    g_ledMode = 2;
    g_ledBlinkUntil = millis() + 600;
  }
}

static void toggleOutage(const char* via) {
  g_simOutage = !g_simOutage;
  Serial.println("[OUTAGE] Simulated Wi-Fi outage = " +
                 String(g_simOutage ? "ON (buffering to flash!)" : "OFF (online again!)") +
                 " [" + String(via) + "]");
  if (!g_simOutage && wifiIsConnected()) {
    flushQueue();
  }
}

static void handleButton() {
  bool cur = digitalRead(PIN_OUTAGE_BUTTON);
  unsigned long now = millis();
  if (cur == LOW && g_lastBtnState == HIGH && (now - g_lastBtnMs) > 250) {
    g_lastBtnMs = now;
    toggleOutage("button GPIO25");
  }
  g_lastBtnState = cur;
}

static void handleSerial() {
  if (!Serial.available()) return;
  char c = (char)Serial.read();
  if (c == '\r' || c == '\n' || c == ' ') return;

  switch (c) {
    case 'h': printHelp(); break;
    case 's': printStatus(); break;
    case 'i': identityPrintInfo(); break;
    case 'o': toggleOutage("serial"); break;
    case 'b': {
      bool synced = false;
      Reading testR;
      testR.boot_count       = g_bootCount;
      testR.unix_ts          = timeGetTimestamp(synced);
      testR.time_synced      = synced;
      testR.is_simulated     = IS_SIMULATED;
      testR.gross_mass_kg    = 24.82f;
      testR.sample_spread_kg = 0.02f;
      testR.quality          = QUALITY_OK_STABLE;
      testR.rssi_dbm         = wifiGetRssi();
      testR.replayed         = false;
      testR.seq              = queueNextSeq();

      uint8_t buf[PACKED_RECORD_SIZE];
      packRecord(testR, buf);
      if (queuePush(testR)) {
        printPackedDebug(buf, testR);
      } else {
        Serial.println("[QUEUE] ERROR: failed to buffer test record.");
      }
      break;
    }
    case 'd': queueDumpSample(10); break;
    case 'f': flushQueue(); break;
    case 't': sensorTare(10); break;
    case 'r':
      Serial.println("[SYS] Soft restarting...");
      delay(100);
      ESP.restart();
      break;
    case 'c':
      queueClear();
      Serial.println("[QUEUE] Cleared.");
      break;
    default:
      Serial.println("[CMD] Unknown '" + String(c) + "' (type 'h' for help).");
      break;
  }
}

static void updateLed() {
  unsigned long now = millis();
  // Signed delta comparison stays safe across the 49.7-day millis() wrap
  bool blinkActive = ((int32_t)(g_ledBlinkUntil - now) > 0);
  if (g_ledMode == 2 && blinkActive) {
    digitalWrite(PIN_STATUS_LED, ((now / 80) % 2) == 0 ? HIGH : LOW);
  } else if (blinkActive) {
    digitalWrite(PIN_STATUS_LED, HIGH);
  } else if (g_simOutage || !wifiIsConnected()) {
    // Slow pulse when offline / buffering to flash
    digitalWrite(PIN_STATUS_LED, ((now % 1000) < 150) ? HIGH : LOW);
  } else {
    digitalWrite(PIN_STATUS_LED, LOW);
  }
}

void setup() {
  Serial.begin(115200);
  delay(200);
  Serial.println("\n=== AeroChip Booting (" + String(FW_VERSION) + ") ===");

  pinMode(PIN_STATUS_LED, OUTPUT);
  pinMode(PIN_OUTAGE_BUTTON, INPUT_PULLUP);
  digitalWrite(PIN_STATUS_LED, LOW);

  if (!queueInit(g_bootCount)) {
    Serial.println("[SYS] WARN: Offline flash queue unavailable; continuing in live-only mode.");
  }
  identityInit();
  sensorInit();
  timeSyncInit();
  wifiInit();
  bleInit();

  timeSyncPoll(wifiIsConnected());
  printHelp();
  printStatus();

  g_lastSampleMs = millis();
}

void loop() {
  handleButton();
  handleSerial();
  wifiPoll(g_simOutage);
  timeSyncPoll(wifiIsConnected());
  updateLed();

  unsigned long now = millis();
  if (now - g_lastSampleMs >= SAMPLE_INTERVAL_MS) {
    g_lastSampleMs = now;

    // If the user paused logging on the website, just send a lightweight
    // two-way heartbeat until they click Start Logging again!
    if (!identityIsLoggingEnabled()) {
      Serial.println("[PAUSED] Logging paused by user — pinging server...");
      wifiPingServer();
      return;
    }

    // Check clock status automatically right before every reading (non-blocking)
    SensorSample s = sensorRead();
    bool synced = false;

    Reading r;
    r.seq              = 0; // Assigned in publishReading()
    r.boot_count       = g_bootCount;
    r.unix_ts          = timeGetTimestamp(synced);
    r.time_synced      = synced;
    r.is_simulated     = IS_SIMULATED;
    r.gross_mass_kg    = s.gross_mass_kg;
    r.sample_spread_kg = s.spread_kg;
    r.quality          = s.quality;
    r.rssi_dbm         = wifiGetRssi();
    r.replayed         = false;

    publishReading(r);
  }
}
