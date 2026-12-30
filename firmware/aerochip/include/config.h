#ifndef CONFIG_H
#define CONFIG_H

// ============================================================================
//  AeroChip Configuration — edit THIS file to change pins, network, or mode.
//  Keep secrets out of Git if you later commit this to a public repo!
// ============================================================================

// ---- Simple AeroChip Identity (matches /registry and QR pairing link) ------
static const char* AEROCHIP_ID     = "meow00";
static const char* CHIP_NAME       = "Main Bench AeroChip";
static const char* CYLINDER_NAME   = "Unassigned Cylinder";
static const char* FW_VERSION      = "0.4.0-simple";
static const bool  IS_SIMULATED    = true;             // Set false ONLY on real hardware!

// ---- Simulation / Hardware Mode Flags --------------------------------------
#define WOKWI_SIM             1   // 1 = Wokwi defaults, 0 = physical hardware notes
#define ENABLE_BLE_FALLBACK   0   // 0 in Wokwi (Wokwi does NOT simulate BLE radio!)
#define ENABLE_MATTER         0   // 0 in Arduino/Wokwi (needs ESP-IDF + esp-matter on real ESP32)
#define AUTO_TARE_ON_BOOT     1   // 1 = okay for Wokwi; SET TO 0 on real hardware so a
                                  // reboot with a cylinder seated won't zero it out!

// ---- Pinout (verified against diagram.json) --------------------------------
static const int PIN_HX711_DOUT    = 4;
static const int PIN_HX711_SCK     = 18;
static const int PIN_STATUS_LED    = 2;   // Onboard / external LED via 220 ohm resistor
static const int PIN_OUTAGE_BUTTON = 25;  // Active-LOW button to toggle simulated Wi-Fi outage

// ---- Calibration (Wokwi 50kg HX711 default = 420.0) ------------------------
static const float CALIBRATION_FACTOR = 420.0f;
static const float PLATFORM_MIN_KG    = -2.0f;   // Below this -> OUT_OF_RANGE flag
static const float PLATFORM_MAX_KG    = 150.0f;  // Above this -> OUT_OF_RANGE flag
static const float NOISY_SPREAD_KG    = 0.25f;   // Max-min burst spread -> OK_NOISY
static const float STEP_CHANGE_KG     = 2.50f;   // Jump vs previous sample -> STEP_CHANGE
static const uint8_t STUCK_LIMIT      = 12;      // Consecutive unchanged repeats after initial read -> STUCK_READING

// ---- Timing (milliseconds) -------------------------------------------------
static const unsigned long SAMPLE_INTERVAL_MS   = 5000;   // 5s for live Wokwi testing (30s-60s in field)
static const unsigned long WIFI_RETRY_MIN_MS    = 5000;   // Exponential backoff start
static const unsigned long WIFI_RETRY_MAX_MS    = 60000;  // Backoff cap
static const unsigned long NTP_RESYNC_MS        = 3600000; // Re-sync clock every 1 hour
static const unsigned long HTTP_TIMEOUT_MS      = 15000;   // Generous for Wokwi TLS handshake

// ---- Wi-Fi Credentials -----------------------------------------------------
static const char* WIFI_SSID     = "Wokwi-GUEST";
static const char* WIFI_PASSWORD = "";

// ---- Backend Server URLs ---------------------------------------------------
// In Wokwi for VS Code (Private Gateway, IP 10.13.37.2), use
//   http://host.wokwi.internal:5000
// to talk directly to server.py on your machine (no ngrok, no TLS!).
// For real hardware or Wokwi browser public gateway, swap back to your
// https://... ngrok URL or production domain.
static const char* SERVER_BASE_URL   = "http://host.wokwi.internal:5000";
static const char* ENDPOINT_SINGLE   = "/api/v1/measurements";
static const char* ENDPOINT_BATCH    = "/api/v1/measurements/batch";
static const char* ENDPOINT_PING     = "/api/v1/ping";
static const bool  TLS_SKIP_VERIFY   = true; // OK for bench/ngrok dev; use Root CA in production!

// ---- NTP Time Settings (stored as UTC unix_ts, formatted with IST_OFFSET_S) -
static const char* NTP_SERVER_1      = "pool.ntp.org";
static const char* NTP_SERVER_2      = "time.google.com";
static const long  IST_OFFSET_S      = 19800;    // UTC + 5:30 (IST)
static const char* TIMEZONE_SUFFIX   = "+05:30";

// ---- Bit-Packed Flash Ring Buffer Settings ---------------------------------
// Each packed record is EXACTLY 10 bytes.
// Keep RING_MAX_RECORDS < 65536 so 16-bit wrapped seq numbers reconstruct cleanly!
// 60,000 * 10 B = 600 KB (fits comfortably inside the 1.375 MB spiffs/LittleFS partition).
//   @ 5s  sampling -> 60,000 * 5s  = ~3.47 days offline
//   @ 30s sampling -> 60,000 * 30s = ~20.8 days offline
//   @ 60s sampling -> 60,000 * 60s = ~41.7 days offline
static const uint32_t RING_MAX_RECORDS = 60000;
static const uint8_t  FLUSH_BATCH_SIZE = 20;    // Upload 20 records per HTTP POST when flushing
static const uint8_t  MAX_FLUSH_BATCHES_PER_TICK = 10; // Drain up to 200 records/tick after outage!

#endif // CONFIG_H
