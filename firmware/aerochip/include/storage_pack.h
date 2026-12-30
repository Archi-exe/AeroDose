#ifndef STORAGE_PACK_H
#define STORAGE_PACK_H

#include <Arduino.h>
#include <stdint.h>
#include "types.h"

// ============================================================================
//  Bit-Packed Binary Record Format — EXACTLY 10 BYTES per reading!
//
//  Why pack bits instead of CSV or JSON?
//    - JSON payload:   ~130 bytes/reading
//    - Minimal CSV:     ~32 bytes/reading  ("2026-12-30T10:15:30+05:30,24.82\n")
//    - PackedRecord:     10 bytes/reading  (3.2x smaller than CSV, ~13x vs JSON!)
//
//  Bit layout (explicit little-endian shifts/masks — NEVER raw C++ bitfields,
//  because C++ bitfield layout is compiler/endianness dependent!):
//
//    Bytes 0..3 (uint32 word0):
//      [bits  0..29] ts_delta      : 30 bits -> seconds since 2026-01-01T00:00:00Z
//                                    (~34 years, until ~2060!) OR uptime seconds
//      [bit      30] time_synced   :  1 bit  -> 1 = UTC epoch offset, 0 = uptime
//      [bit      31] is_simulated  :  1 bit  -> 1 = Wokwi/sim, 0 = real hardware
//
//    Bytes 4..6 (uint32 word1, low 24 bits):
//      [bits  0..13] mass_enc      : 14 bits -> fixed-point 0.01 kg (10 g) steps,
//                                    offset by +5.00 kg => -5.00 to +158.83 kg
//      [bits 14..16] quality       :  3 bits -> QualityCode (0..7)
//      [bits 17..23] rssi_enc      :  7 bits -> 0 = offline/unknown, 1..127 = -dBm
//
//    Bytes 7..8 (uint16 seq16):
//      [bits  0..15] seq_low       : 16 bits -> low 16 bits of monotonic seq
//
//    Byte 9 (uint8 crc8):
//      CRC-8/SMBUS (poly 0x07, init 0x00) over bytes 0..8 for corruption detection!
// ============================================================================

static const size_t   PACKED_RECORD_SIZE = 10;
static const uint32_t EPOCH_2026_UTC     = 1767225600UL; // 2026-01-01T00:00:00Z
static const float    MASS_OFFSET_KG     = 5.0f;         // Allows down to -5.00 kg
static const float    MASS_SCALE         = 100.0f;       // 0.01 kg (10 g) resolution
static const uint16_t MASS_MAX_ENC       = 16383;        // 2^14 - 1 => +158.83 kg

// Encode a Reading into exactly 10 bytes.
void packRecord(const Reading& in, uint8_t out[PACKED_RECORD_SIZE]);

// Decode 10 bytes back into a Reading. Returns false if CRC-8 fails!
// refNextSeq and bootCount reconstruct full 32-bit seq & device boot context.
bool unpackRecord(const uint8_t in[PACKED_RECORD_SIZE],
                  uint32_t refNextSeq,
                  uint32_t bootCount,
                  Reading& out);

// CRC-8/SMBUS helper (also reused for the ring-buffer header!).
uint8_t computeCrc8(const uint8_t* data, size_t len);

// Debug helper: prints raw hex + binary fields to Serial for learning.
void printPackedDebug(const uint8_t buf[PACKED_RECORD_SIZE], const Reading& r);

#endif // STORAGE_PACK_H
