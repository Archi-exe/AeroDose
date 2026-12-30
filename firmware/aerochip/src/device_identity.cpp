#include "device_identity.h"
#include "config.h"
#include <Preferences.h>

#if __has_include("secrets.h")
  #include "secrets.h"
#else
  #define AEROCHIP_KEY ""
#endif

static String g_aerochipId;
static String g_chipName;
static String g_cylinderName;
static String g_chipKey;
static bool   g_loggingEnabled = true;

void identityInit() {
  Preferences prefs;
  prefs.begin("ad_id", false);

  g_aerochipId   = prefs.getString("chip_id", "");
  g_chipName     = prefs.getString("chip_name", "");
  g_cylinderName = prefs.getString("cyl_name", "");
  g_chipKey      = prefs.getString("chip_key", "");

  if (g_aerochipId.length() == 0) {
    g_aerochipId = AEROCHIP_ID;
    prefs.putString("chip_id", g_aerochipId);
  }
  if (g_chipName.length() == 0) {
    g_chipName = CHIP_NAME;
    prefs.putString("chip_name", g_chipName);
  }
  if (g_cylinderName.length() == 0) {
    g_cylinderName = CYLINDER_NAME;
    prefs.putString("cyl_name", g_cylinderName);
  }
  // Sync key from secrets.h if NVS doesn't have one yet
  if (g_chipKey.length() == 0 && strlen(AEROCHIP_KEY) > 0) {
    g_chipKey = AEROCHIP_KEY;
    prefs.putString("chip_key", g_chipKey);
  }
  prefs.end();

  identityPrintInfo();
}

const char* identityGetId()           { return g_aerochipId.c_str(); }
const char* identityGetName()         { return g_chipName.c_str(); }
const char* identityGetCylinderName() { return g_cylinderName.c_str(); }
const char* identityGetKey()          { return g_chipKey.c_str(); }
bool        identityHasKey()          { return g_chipKey.length() > 0; }
bool        identityIsLoggingEnabled(){ return g_loggingEnabled; }

void identitySetLoggingEnabled(bool enabled) {
  if (g_loggingEnabled != enabled) {
    g_loggingEnabled = enabled;
    Serial.println(String("[SYNC] Server set logging_enabled = ") + (enabled ? "ON" : "PAUSED"));
  }
}

void identitySetCylinderName(const String& name) {
  if (name.length() == 0 || name == g_cylinderName) return;
  g_cylinderName = name;
  Preferences prefs;
  prefs.begin("ad_id", false);
  prefs.putString("cyl_name", g_cylinderName);
  prefs.end();
  Serial.println("[SYNC] Server updated cylinder_name -> " + g_cylinderName);
}

String identityGetQrUri() {
  String k = (g_chipKey.length() > 0) ? g_chipKey : "UNSET";
  return "aerodose://pair?id=" + g_aerochipId + "&key=" + k;
}

void identityPrintInfo() {
  Serial.println("\n--- AeroChip Identity ---");
  Serial.println("aerochip_id   : " + g_aerochipId);
  Serial.println("chip_name     : " + g_chipName);
  Serial.println("cylinder_name : " + g_cylinderName);
  Serial.println("chip_key      : " + (identityHasKey() ? g_chipKey : String("(none)")));
  Serial.println("QR link       : " + identityGetQrUri());
  Serial.println("-------------------------\n");
}
