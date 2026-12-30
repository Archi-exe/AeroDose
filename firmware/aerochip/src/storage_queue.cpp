/**
 * @file storage_queue.cpp
 * @brief LittleFS circular ring buffer (/ring.bin) with CRC-8 header and NVS seq blocks.
 */

#include "storage_queue.h"
#include "config.h"
#include <LittleFS.h>
#include <Preferences.h>

// ============================================================================
//  Persistent metadata header stored atomically in /ring.hdr
// ============================================================================
static const char*    RING_DATA_PATH = "/ring.bin";
static const char*    RING_HDR_PATH  = "/ring.hdr";
static const char*    RING_TMP_PATH  = "/ring.hdr.tmp";
static const uint32_t RING_MAGIC     = 0xAE20D05EUL; // "AERO DOSE"
static const uint16_t RING_VERSION   = 1;
static const uint32_t SEQ_BLOCK_SIZE = 1000;         // NVS write once per 1000 readings

struct __attribute__((packed)) RingHeader {
  uint32_t magic;
  uint16_t version;
  uint16_t record_size;
  uint32_t capacity;
  uint32_t head;          // Oldest slot index (0..capacity-1)
  uint32_t tail;          // Next write slot index (0..capacity-1)
  uint32_t count;         // Valid slots currently buffered
  uint32_t dropped_count; // Total oldest slots overwritten while full
  uint32_t next_seq;      // Next sequence number to assign
  uint8_t  crc8;          // CRC-8 over all preceding bytes
};

static RingHeader  g_hdr;
static Preferences g_prefs;
static uint32_t    g_seqBase   = 0;
static uint32_t    g_bootCount = 0;
static bool        g_mounted   = false;

static bool saveHeaderAtomic() {
  g_hdr.crc8 = computeCrc8((const uint8_t*)&g_hdr, sizeof(RingHeader) - 1);

  File tmp = LittleFS.open(RING_TMP_PATH, "w");
  if (!tmp) {
    Serial.println("[QUEUE] ERROR: cannot open temp header for write!");
    return false;
  }
  size_t written = tmp.write((const uint8_t*)&g_hdr, sizeof(RingHeader));
  tmp.flush();
  tmp.close();

  if (written != sizeof(RingHeader)) {
    LittleFS.remove(RING_TMP_PATH);
    return false;
  }

  // Atomic replace so a power cut mid-write can't leave a half-written header!
  if (LittleFS.exists(RING_HDR_PATH)) {
    LittleFS.remove(RING_HDR_PATH);
  }
  return LittleFS.rename(RING_TMP_PATH, RING_HDR_PATH);
}

static bool loadHeader() {
  if (!LittleFS.exists(RING_HDR_PATH)) return false;

  File f = LittleFS.open(RING_HDR_PATH, "r");
  if (!f || f.size() != sizeof(RingHeader)) {
    if (f) f.close();
    return false;
  }

  RingHeader tmp;
  size_t n = f.read((uint8_t*)&tmp, sizeof(RingHeader));
  f.close();
  if (n != sizeof(RingHeader)) return false;

  uint8_t calc = computeCrc8((const uint8_t*)&tmp, sizeof(RingHeader) - 1);
  if (calc != tmp.crc8) {
    Serial.println("[QUEUE] WARN: header CRC mismatch!");
    return false;
  }
  if (tmp.magic != RING_MAGIC || tmp.version != RING_VERSION ||
      tmp.record_size != PACKED_RECORD_SIZE || tmp.capacity != RING_MAX_RECORDS) {
    Serial.println("[QUEUE] WARN: header format changed, resetting queue.");
    return false;
  }
  if (tmp.head >= tmp.capacity || tmp.tail >= tmp.capacity || tmp.count > tmp.capacity) {
    return false;
  }

  g_hdr = tmp;
  return true;
}

static void advanceSeqBaseIfNeeded(uint32_t seq) {
  if (seq >= g_seqBase) {
    g_seqBase = seq + SEQ_BLOCK_SIZE;
    g_prefs.putUInt("seq_base", g_seqBase);
  }
}

bool queueInit(uint32_t& outBootCount) {
  // NVS tracks boot count and seq_base block (wear-leveled by ESP-IDF!)
  g_prefs.begin("aerodose", false);
  g_bootCount = g_prefs.getUInt("boot", 0) + 1;
  g_prefs.putUInt("boot", g_bootCount);
  g_seqBase = g_prefs.getUInt("seq_base", 1);
  outBootCount = g_bootCount;

  // Mount LittleFS (formats on first use). Explicit "spiffs" label matches
  // partitions.csv on all Arduino-ESP32 versions (2.x / 3.x / 4.x).
  if (!LittleFS.begin(true, "/littlefs", 10, "spiffs")) {
    Serial.println("[QUEUE] ERROR: LittleFS mount failed! (partition 'spiffs')");
    g_mounted = false;
    return false;
  }
  g_mounted = true;

  if (loadHeader()) {
    // Sanity-check that /ring.bin exists if count > 0
    if (g_hdr.count > 0 && !LittleFS.exists(RING_DATA_PATH)) {
      Serial.println("[QUEUE] WARN: /ring.bin missing, resetting count to 0.");
      g_hdr.head = g_hdr.tail = g_hdr.count = 0;
      saveHeaderAtomic();
    }
    advanceSeqBaseIfNeeded(g_hdr.next_seq);
    Serial.println("[QUEUE] Loaded ring header: count=" + String(g_hdr.count) +
                   " / " + String(g_hdr.capacity) +
                   " | next_seq=" + String(g_hdr.next_seq) +
                   " | dropped=" + String(g_hdr.dropped_count));
  } else {
    g_hdr.magic         = RING_MAGIC;
    g_hdr.version       = RING_VERSION;
    g_hdr.record_size   = (uint16_t)PACKED_RECORD_SIZE;
    g_hdr.capacity      = RING_MAX_RECORDS;
    g_hdr.head          = 0;
    g_hdr.tail          = 0;
    g_hdr.count         = 0;
    g_hdr.dropped_count = 0;
    g_hdr.next_seq      = g_seqBase;
    advanceSeqBaseIfNeeded(g_hdr.next_seq);
    saveHeaderAtomic();
    Serial.println("[QUEUE] Fresh ring buffer initialized (capacity=" +
                   String(g_hdr.capacity) + " records = " +
                   String(g_hdr.capacity * PACKED_RECORD_SIZE / 1024) + " KB).");
  }

  return true;
}

uint32_t queueNextSeq() {
  uint32_t seq = g_hdr.next_seq++;
  advanceSeqBaseIfNeeded(g_hdr.next_seq);
  return seq;
}

bool queuePush(const Reading& r) {
  if (!g_mounted) return false;

  uint8_t packed[PACKED_RECORD_SIZE];
  packRecord(r, packed);

  // Open existing file for in-place seek+write ("r+"), or create ("w+")
  File f;
  if (LittleFS.exists(RING_DATA_PATH)) {
    f = LittleFS.open(RING_DATA_PATH, "r+");
  } else {
    f = LittleFS.open(RING_DATA_PATH, "w+");
  }
  if (!f) {
    Serial.println("[QUEUE] ERROR: cannot open /ring.bin for push!");
    return false;
  }

  uint32_t offset = g_hdr.tail * PACKED_RECORD_SIZE;
  if (!f.seek(offset, SeekSet)) {
    f.close();
    Serial.println("[QUEUE] ERROR: seek failed at offset " + String(offset));
    return false;
  }

  size_t w = f.write(packed, PACKED_RECORD_SIZE);
  f.flush();
  f.close();
  if (w != PACKED_RECORD_SIZE) {
    Serial.println("[QUEUE] ERROR: short write!");
    return false;
  }

  g_hdr.tail = (g_hdr.tail + 1) % g_hdr.capacity;
  if (g_hdr.count == g_hdr.capacity) {
    // Ring full: overwrite oldest slot & keep honest drop counter
    g_hdr.head = (g_hdr.head + 1) % g_hdr.capacity;
    g_hdr.dropped_count++;
  } else {
    g_hdr.count++;
  }

  if (!saveHeaderAtomic()) {
    Serial.println("[QUEUE] WARN: failed to persist updated ring header!");
  }

  Serial.println("[QUEUE] Buffered 10B record #" + String(r.seq) +
                 " (depth=" + String(g_hdr.count) + "/" + String(g_hdr.capacity) + ")");
  return true;
}

uint32_t queuePeekBatch(Reading* outBatch, uint8_t maxItems, uint32_t& outSlotsConsumed) {
  outSlotsConsumed = 0;
  if (!g_mounted || g_hdr.count == 0 || maxItems == 0) return 0;

  File f = LittleFS.open(RING_DATA_PATH, "r");
  if (!f) return 0;

  uint32_t toScan = g_hdr.count;
  uint32_t idx    = g_hdr.head;
  uint32_t good   = 0;

  while (outSlotsConsumed < toScan && good < maxItems) {
    uint32_t offset = idx * PACKED_RECORD_SIZE;
    if (!f.seek(offset, SeekSet)) break;

    uint8_t buf[PACKED_RECORD_SIZE];
    if (f.read(buf, PACKED_RECORD_SIZE) != PACKED_RECORD_SIZE) {
      Serial.println("[QUEUE] WARN: short read at slot " + String(idx) + ", skipping.");
      outSlotsConsumed++;
      idx = (idx + 1) % g_hdr.capacity;
      continue;
    }

    Reading decoded;
    if (unpackRecord(buf, g_hdr.next_seq, g_bootCount, decoded)) {
      outBatch[good++] = decoded;
    } else {
      Serial.println("[QUEUE] WARN: CRC-8 corrupt slot " + String(idx) + ", skipping!");
    }

    outSlotsConsumed++;
    idx = (idx + 1) % g_hdr.capacity;
  }

  f.close();
  return good;
}

bool queuePopCount(uint32_t n) {
  if (!g_mounted) return false;
  if (n == 0) return true;
  if (n > g_hdr.count) n = g_hdr.count;

  g_hdr.head = (g_hdr.head + n) % g_hdr.capacity;
  g_hdr.count -= n;

  // When completely drained, reset file to 0 bytes so flash stays clean!
  if (g_hdr.count == 0) {
    g_hdr.head = 0;
    g_hdr.tail = 0;
    if (LittleFS.exists(RING_DATA_PATH)) {
      LittleFS.remove(RING_DATA_PATH);
    }
  }
  return saveHeaderAtomic();
}

bool queueClear() {
  if (!g_mounted) return false;
  g_hdr.head = 0;
  g_hdr.tail = 0;
  g_hdr.count = 0;
  g_hdr.dropped_count = 0;
  if (LittleFS.exists(RING_DATA_PATH)) {
    LittleFS.remove(RING_DATA_PATH);
  }
  return saveHeaderAtomic();
}

QueueStats queueGetStats() {
  QueueStats s;
  s.count         = g_hdr.count;
  s.capacity      = g_hdr.capacity;
  s.dropped_count = g_hdr.dropped_count;
  s.next_seq      = g_hdr.next_seq;
  s.file_bytes    = 0;

  if (g_mounted && LittleFS.exists(RING_DATA_PATH)) {
    File f = LittleFS.open(RING_DATA_PATH, "r");
    if (f) {
      s.file_bytes = f.size();
      f.close();
    }
  }
  return s;
}

void queueDumpSample(uint8_t maxRows) {
  Serial.println("--- RING BUFFER DUMP ---");
  QueueStats st = queueGetStats();
  Serial.println("count=" + String(st.count) + " | capacity=" + String(st.capacity) +
                 " | file_bytes=" + String(st.file_bytes) +
                 " | dropped=" + String(st.dropped_count));
  if (st.count == 0 || !g_mounted) {
    Serial.println("(empty)");
    return;
  }

  File f = LittleFS.open(RING_DATA_PATH, "r");
  if (!f) return;

  uint32_t show = (st.count < maxRows) ? st.count : maxRows;
  uint32_t idx  = g_hdr.head;
  for (uint32_t i = 0; i < show; i++) {
    f.seek(idx * PACKED_RECORD_SIZE, SeekSet);
    uint8_t buf[PACKED_RECORD_SIZE];
    if (f.read(buf, PACKED_RECORD_SIZE) != PACKED_RECORD_SIZE) break;
    Reading r;
    if (unpackRecord(buf, g_hdr.next_seq, g_bootCount, r)) {
      Serial.println("[" + String(i) + " @ slot " + String(idx) + "]");
      printPackedDebug(buf, r);
    } else {
      Serial.println("[" + String(i) + " @ slot " + String(idx) + "] CRC FAIL!");
    }
    idx = (idx + 1) % g_hdr.capacity;
  }
  f.close();
}
