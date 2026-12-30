#ifndef STORAGE_QUEUE_H
#define STORAGE_QUEUE_H

#include <Arduino.h>
#include <stdint.h>
#include "types.h"
#include "storage_pack.h"

// ============================================================================
//  Flash-Backed Binary Ring Buffer (LittleFS)
//
//  Stores fixed-size 10-byte PackedRecords in /ring.bin with an atomically
//  updated metadata header (/ring.hdr via write-to-.tmp + rename).
//
//  Benefits over appending to a CSV file:
//    - Fixed record size -> O(1) push/pop/peek, zero full-file rewrites in RAM
//    - Bounded disk usage -> overwrites oldest when full (counts dropped_count)
//    - CRC-8 per record + CRC-8 on header -> catches partial/corrupted writes
//    - Persists monotonic seq & boot_count across soft resets (plus an NVS
//      seq_base block safeguard so seq stays unique even if LittleFS resets!)
// ============================================================================

bool queueInit(uint32_t& outBootCount);
uint32_t queueNextSeq();

bool queuePush(const Reading& r);

// Reads up to maxItems valid records from the oldest end without removing them.
// outSlotsConsumed reports how many physical slots were scanned (including any
// corrupted CRC slot) so queuePopCount() never gets stuck on a bad record.
uint32_t queuePeekBatch(Reading* outBatch, uint8_t maxItems, uint32_t& outSlotsConsumed);

bool queuePopCount(uint32_t n);
bool queueClear();

QueueStats queueGetStats();
void queueDumpSample(uint8_t maxRows = 10);

#endif // STORAGE_QUEUE_H
