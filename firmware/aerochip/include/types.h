#ifndef TYPES_H
#define TYPES_H

#include <Arduino.h>
#include <stdint.h>

// ============================================================================
//  Shared data types passed between Sensor -> Storage -> Transports -> Server.
//  Decoupling everything behind these structs lets you swap HX711, LittleFS,
//  Wi-Fi, or BLE independently without rewriting the rest of the firmware.
// ============================================================================

// Fits in 3 bits (0..7) inside our 10-byte PackedRecord!
enum QualityCode : uint8_t {
  QUALITY_OK_STABLE     = 0,
  QUALITY_OK_NOISY      = 1,
  QUALITY_OUT_OF_RANGE  = 2,
  QUALITY_SENSOR_TIMEOUT= 3,
  QUALITY_STUCK_READING = 4,
  QUALITY_BOOT_TARED    = 5,
  QUALITY_STEP_CHANGE   = 6,
  QUALITY_RESERVED      = 7
};

inline const char* qualityToString(QualityCode q) {
  switch (q) {
    case QUALITY_OK_STABLE:      return "OK_STABLE";
    case QUALITY_OK_NOISY:       return "OK_NOISY";
    case QUALITY_OUT_OF_RANGE:   return "OUT_OF_RANGE";
    case QUALITY_SENSOR_TIMEOUT: return "SENSOR_TIMEOUT";
    case QUALITY_STUCK_READING:  return "STUCK_READING";
    case QUALITY_BOOT_TARED:     return "BOOT_TARED";
    case QUALITY_STEP_CHANGE:    return "STEP_CHANGE";
    default:                     return "UNKNOWN";
  }
}

// Rich in-RAM reading used for LIVE sends (and unpacked from flash on replay).
struct Reading {
  uint32_t    seq;              // Monotonic per-device sequence number
  uint32_t    boot_count;       // Incremented on each ESP32 boot (stored in NVS)
  uint32_t    unix_ts;          // UTC epoch seconds (when time_synced == true), else uptime seconds
  bool        time_synced;      // true = unix_ts is real UTC; false = seconds since boot
  bool        is_simulated;     // true = Wokwi/virtual; false = real hardware
  float       gross_mass_kg;    // Filtered gross mass (kg)
  float       sample_spread_kg; // Burst max - min (kg), -1 if unavailable (e.g. from 10-byte record)
  QualityCode quality;          // Measurement quality enum (0..7)
  int8_t      rssi_dbm;         // Wi-Fi RSSI in dBm (-1..-127), or 0 if offline/unknown
  bool        replayed;         // true = came out of flash ring buffer
};

// Result of attempting to send via a transport (Wi-Fi or BLE).
enum TransportStatus : uint8_t {
  TRANSPORT_OK = 0,
  TRANSPORT_UNAVAILABLE,   // Link down (no Wi-Fi / no BLE central connected)
  TRANSPORT_FAILED,        // Link was up, send timed out or server rejected
  TRANSPORT_DISABLED       // Compiled out (e.g. BLE in Wokwi)
};

// Statistics reported by the flash ring buffer for diagnostics & compression math.
struct QueueStats {
  uint32_t count;          // Unsent records currently stored
  uint32_t capacity;       // Max records allowed in ring buffer
  uint32_t dropped_count;  // Oldest records overwritten because buffer filled up
  uint32_t next_seq;       // Next sequence number to assign
  uint32_t file_bytes;     // Actual bytes occupied by /ring.bin
};

#endif // TYPES_H
