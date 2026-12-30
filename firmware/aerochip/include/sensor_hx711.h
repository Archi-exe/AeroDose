#ifndef SENSOR_HX711_H
#define SENSOR_HX711_H

#include <Arduino.h>
#include "types.h"

// ============================================================================
//  Sensor module: isolates HX711 hardware reading, median filtering, and
//  basic data-quality checks. Later you can swap this for a simulator source
//  without touching storage or networking!
// ============================================================================

struct SensorSample {
  float       gross_mass_kg;
  float       spread_kg;
  QualityCode quality;
};

void sensorInit();
void sensorTare(uint8_t samples = 10);
SensorSample sensorRead();

#endif // SENSOR_HX711_H
