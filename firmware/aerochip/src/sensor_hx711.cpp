/**
 * @file sensor_hx711.cpp
 * @brief HX711 load-cell acquisition with 5-sample median filtering and quality flags.
 */

#include "sensor_hx711.h"
#include "config.h"
#include <HX711.h>
#include <math.h>

static HX711 g_scale;
static bool  g_hasPrev        = false;
static float g_prevMassKg     = 0.0f;
static long  g_lastRounded10g = 0;
static uint8_t g_stuckCount   = 0;

static void insertionSort(float* arr, uint8_t n) {
  for (uint8_t i = 1; i < n; i++) {
    float key = arr[i];
    int j = (int)i - 1;
    while (j >= 0 && arr[j] > key) {
      arr[j + 1] = arr[j];
      j--;
    }
    arr[j + 1] = key;
  }
}

void sensorInit() {
  g_scale.begin(PIN_HX711_DOUT, PIN_HX711_SCK);
  if (CALIBRATION_FACTOR == 0.0f) {
    Serial.println("[SENSOR] WARN: CALIBRATION_FACTOR is 0; defaulting to 1.0f to avoid div-by-zero.");
    g_scale.set_scale(1.0f);
  } else {
    g_scale.set_scale(CALIBRATION_FACTOR);
  }

#if AUTO_TARE_ON_BOOT
  Serial.println("[SENSOR] AUTO_TARE_ON_BOOT=1 -> taring (Wokwi mode).");
  Serial.println("[SENSOR] REMINDER: set AUTO_TARE_ON_BOOT=0 on real hardware!");
  sensorTare(10);
#else
  Serial.println("[SENSOR] AUTO_TARE_ON_BOOT=0 -> skipping boot tare (safe hardware mode).");
#endif
}

void sensorTare(uint8_t samples) {
  if (g_scale.wait_ready_timeout(1000)) {
    g_scale.tare(samples);
    g_hasPrev = false;
    g_stuckCount = 0;
    Serial.println("[SENSOR] Scale tared to 0.00 kg.");
  } else {
    Serial.println("[SENSOR] Tare failed: HX711 not ready!");
  }
}

SensorSample sensorRead() {
  SensorSample out;
  out.gross_mass_kg = 0.0f;
  out.spread_kg     = -1.0f;
  out.quality       = QUALITY_SENSOR_TIMEOUT;

  // Burst of 5 samples -> median rejects single-sample electrical spikes
  // much better than a raw mean (scale.get_units(5)).
  const uint8_t N = 5;
  float buf[N];
  uint8_t got = 0;

  for (uint8_t i = 0; i < N; i++) {
    if (g_scale.wait_ready_timeout(250)) {
      buf[got++] = g_scale.get_units(1);
    }
  }

  if (got == 0) {
    return out; // SENSOR_TIMEOUT
  }

  insertionSort(buf, got);
  float median = buf[got / 2];
  float spread = (got >= 2) ? (buf[got - 1] - buf[0]) : 0.0f;

  out.gross_mass_kg = median;
  out.spread_kg     = spread;

  // 1) Physical range check
  if (median < PLATFORM_MIN_KG || median > PLATFORM_MAX_KG) {
    out.quality = QUALITY_OUT_OF_RANGE;
    g_hasPrev = true;
    g_prevMassKg = median;
    return out;
  }

  // 2) Stuck-sensor check (identical readings repeated across many cycles)
  long rounded10g = lroundf(median * 100.0f);
  if (g_hasPrev && rounded10g == g_lastRounded10g && fabsf(median) > 0.05f) {
    if (g_stuckCount < 255) g_stuckCount++;
  } else {
    g_stuckCount = 0;
  }
  g_lastRounded10g = rounded10g;

  // 3) Sudden discontinuity check (possible cylinder swap / removal!)
  bool isStep = g_hasPrev && fabsf(median - g_prevMassKg) >= STEP_CHANGE_KG;
  g_hasPrev = true;
  g_prevMassKg = median;

  if (isStep) {
    out.quality = QUALITY_STEP_CHANGE;
  } else if (g_stuckCount >= STUCK_LIMIT) {
    out.quality = QUALITY_STUCK_READING;
  } else if (got < 2 || spread >= NOISY_SPREAD_KG) {
    // A single timed-out sample has zero spread — never mark it OK_STABLE
    out.quality = QUALITY_OK_NOISY;
  } else {
    out.quality = QUALITY_OK_STABLE;
  }

  return out;
}
