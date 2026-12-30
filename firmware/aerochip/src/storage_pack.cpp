/**
 * @file storage_pack.cpp
 * @brief Explicit bit-packed 10-byte record codec with CRC-8/SMBUS integrity checking.
 *
 * Uses portable bit shifts and masks (never compiler-dependent C++ bitfields).
 */

#include "storage_pack.h"
#include "time_sync.h"
#include <math.h>

// CRC-8/SMBUS (polynomial 0x07, init 0x00)
uint8_t computeCrc8(const uint8_t* data, size_t len) {
  uint8_t crc = 0x00;
  for (size_t i = 0; i < len; i++) {
    crc ^= data[i];
    for (uint8_t b = 0; b < 8; b++) {
      if (crc & 0x80) {
        crc = (uint8_t)((crc << 1) ^ 0x07);
      } else {
        crc = (uint8_t)(crc << 1);
      }
    }
  }
  return crc;
}

void packRecord(const Reading& in, uint8_t out[PACKED_RECORD_SIZE]) {
  // ---- Word 0 (bytes 0..3): ts_delta[29:0] | time_synced[30] | is_simulated[31]
  bool synced = in.time_synced && (in.unix_ts >= EPOCH_2026_UTC);
  uint32_t tsDelta = synced ? (in.unix_ts - EPOCH_2026_UTC) : in.unix_ts;
  tsDelta &= 0x3FFFFFFFUL; // Keep strictly within 30 bits (~34 years)

  uint32_t word0 = tsDelta;
  if (synced)          word0 |= (1UL << 30);
  if (in.is_simulated) word0 |= (1UL << 31);

  out[0] = (uint8_t)(word0 & 0xFF);
  out[1] = (uint8_t)((word0 >> 8) & 0xFF);
  out[2] = (uint8_t)((word0 >> 16) & 0xFF);
  out[3] = (uint8_t)((word0 >> 24) & 0xFF);

  // ---- Word 1 (bytes 4..6): mass_enc[13:0] | quality[16:14] | rssi_enc[23:17]
  uint8_t qual = (uint8_t)in.quality & 0x07;
  long scaled = 0;
  if (!isfinite(in.gross_mass_kg)) {
    // Never pass NaN/Inf into lroundf (undefined behavior)
    scaled = 0;
    qual = QUALITY_OUT_OF_RANGE;
  } else {
    scaled = lroundf((in.gross_mass_kg + MASS_OFFSET_KG) * MASS_SCALE);
  }

  if (scaled < 0) {
    scaled = 0;
    qual = QUALITY_OUT_OF_RANGE;
  } else if (scaled > (long)MASS_MAX_ENC) {
    scaled = (long)MASS_MAX_ENC;
    qual = QUALITY_OUT_OF_RANGE;
  }

  uint8_t rssiEnc = 0;
  if (in.rssi_dbm < 0) {
    int mag = -((int)in.rssi_dbm);
    if (mag > 127) mag = 127;
    rssiEnc = (uint8_t)mag;
  }

  uint32_t word1 = ((uint32_t)scaled & 0x3FFFUL)
                 | (((uint32_t)qual & 0x07UL) << 14)
                 | (((uint32_t)rssiEnc & 0x7FUL) << 17);

  out[4] = (uint8_t)(word1 & 0xFF);
  out[5] = (uint8_t)((word1 >> 8) & 0xFF);
  out[6] = (uint8_t)((word1 >> 16) & 0xFF);

  // ---- Seq16 (bytes 7..8)
  uint16_t seq16 = (uint16_t)(in.seq & 0xFFFFUL);
  out[7] = (uint8_t)(seq16 & 0xFF);
  out[8] = (uint8_t)((seq16 >> 8) & 0xFF);

  // ---- CRC-8 (byte 9) over bytes 0..8
  out[9] = computeCrc8(out, 9);
}

bool unpackRecord(const uint8_t in[PACKED_RECORD_SIZE],
                  uint32_t refNextSeq,
                  uint32_t bootCount,
                  Reading& out) {
  if (computeCrc8(in, 9) != in[9]) {
    return false; // Corrupted record!
  }

  uint32_t word0 = ((uint32_t)in[0])
                 | ((uint32_t)in[1] << 8)
                 | ((uint32_t)in[2] << 16)
                 | ((uint32_t)in[3] << 24);

  uint32_t tsDelta   = word0 & 0x3FFFFFFFUL;
  bool     synced    = ((word0 >> 30) & 0x01UL) != 0;
  bool     simulated = ((word0 >> 31) & 0x01UL) != 0;

  uint32_t word1 = ((uint32_t)in[4])
                 | ((uint32_t)in[5] << 8)
                 | ((uint32_t)in[6] << 16);

  uint16_t massEnc = (uint16_t)(word1 & 0x3FFFUL);
  uint8_t  qual    = (uint8_t)((word1 >> 14) & 0x07UL);
  uint8_t  rssiEnc = (uint8_t)((word1 >> 17) & 0x7FUL);

  uint16_t seq16 = (uint16_t)in[7] | ((uint16_t)in[8] << 8);

  // Reconstruct full 32-bit monotonic seq (valid as long as queue < 65,536!)
  uint32_t fullSeq = (refNextSeq & 0xFFFF0000UL) | seq16;
  if (fullSeq >= refNextSeq && refNextSeq >= 0x10000UL) {
    fullSeq -= 0x10000UL;
  }

  out.seq              = fullSeq;
  out.boot_count       = bootCount;
  out.time_synced      = synced;
  out.unix_ts          = synced ? (EPOCH_2026_UTC + tsDelta) : tsDelta;
  out.is_simulated     = simulated;
  out.gross_mass_kg    = ((float)massEnc / MASS_SCALE) - MASS_OFFSET_KG;
  out.sample_spread_kg = -1.0f; // Not stored in 10-byte packed record
  out.quality          = (QualityCode)qual;
  out.rssi_dbm         = (rssiEnc == 0) ? 0 : (int8_t)(-((int)rssiEnc));
  out.replayed         = true;
  return true;
}

void printPackedDebug(const uint8_t buf[PACKED_RECORD_SIZE], const Reading& r) {
  Serial.print("  HEX[10B]: ");
  for (size_t i = 0; i < PACKED_RECORD_SIZE; i++) {
    if (buf[i] < 0x10) Serial.print('0');
    Serial.print(buf[i], HEX);
    Serial.print(' ');
  }
  Serial.println();
  Serial.print("  DECODED : seq=" + String(r.seq));
  Serial.print(" | ts=" + timeFormatIsoIst(r.unix_ts, r.time_synced));
  Serial.print(" | mass=" + String(r.gross_mass_kg, 2) + "kg");
  Serial.print(" | qual=" + String(qualityToString(r.quality)));
  Serial.print(" | rssi=" + String(r.rssi_dbm) + "dBm");
  Serial.print(" | sim=" + String(r.is_simulated ? 1 : 0));
  Serial.println(" | crc=0x" + String(buf[9], HEX));
}
