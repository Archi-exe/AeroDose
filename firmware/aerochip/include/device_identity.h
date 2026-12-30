#ifndef DEVICE_IDENTITY_H
#define DEVICE_IDENTITY_H

#include <Arduino.h>

// ============================================================================
//  AeroChip Identity (Simple Credentials + QR Link)
//
//  Stores just 4 easy-to-read fields:
//    - aerochip_id   : e.g. "meow00" (later "kitchen-02", "AD-0042", etc.)
//    - chip_name     : e.g. "Main Bench AeroChip"
//    - cylinder_name : e.g. "Unassigned Cylinder"
//    - chip_key      : simple login key shared by the chip and its QR sticker
//
//  QR URI format: aerodose://pair?id=meow00&key=<chip_key>
// ============================================================================

void identityInit();

const char* identityGetId();
const char* identityGetName();
const char* identityGetCylinderName();
const char* identityGetKey();
bool        identityHasKey();
bool        identityIsLoggingEnabled();
void        identitySetLoggingEnabled(bool enabled);
void        identitySetCylinderName(const String& name);
String      identityGetQrUri();
void        identityPrintInfo();

#endif // DEVICE_IDENTITY_H
