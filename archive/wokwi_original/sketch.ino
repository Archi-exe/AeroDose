#include <WiFi.h>
#include <WiFiClientSecure.h>
#include <HTTPClient.h>
#include <LittleFS.h>
#include "time.h"
#include "HX711.h"

// 1. Wi-Fi Credentials
const char* ssid     = "Wokwi-GUEST";
const char* password = "";

// 2. Tunnel URL (Check exact domain ending in your terminal + add /data)
const char* serverUrl = "http://factsheet-suction-afar.ngrok-free.dev/data";

// 3. NTP Time Settings (IST = UTC + 5:30 = 19800 seconds)
const char* ntpServer = "pool.ntp.org";
const long  gmtOffset_sec = 19800;
const int   daylightOffset_sec = 0;

// 4. HX711 Setup
const int LOADCELL_DOUT_PIN = 4;
const int LOADCELL_SCK_PIN  = 18;
float calibration_factor = 420.0;

HX711 scale;
const char* QUEUE_FILE = "/queue.csv";

// Get ISO timestamp
String getTimestamp() {
  struct tm timeinfo;
  if (!getLocalTime(&timeinfo)) {
    return "UNSYNCED_" + String(millis() / 1000) + "s";
  }
  char timeStr[30];
  strftime(timeStr, sizeof(timeStr), "%Y-%m-%dT%H:%M:%S+05:30", &timeinfo);
  return String(timeStr);
}

// Send a single reading via HTTPS POST
bool sendToServer(String timestamp, float weight) {
  if (WiFi.status() != WL_CONNECTED) return false;

  HTTPClient http;
  const char* headerKeys[] = {"Location"};
  http.collectHeaders(headerKeys, 1);

  http.begin(serverUrl); // Keep http://ngrok-free.dev
  http.addHeader("Content-Type", "application/json");
  http.addHeader("ngrok-skip-browser-warning", "true");
  http.setTimeout(5000);

  String payload = "{\"timestamp\":\"" + timestamp + "\",\"weight\":" + String(weight, 2) + "}";
  int code = http.POST(payload);

  Serial.println("HTTP Code: " + String(code));
  if (code == 307 || code == 308 || code == 301 || code == 302) {
    String newUrl = http.header("Location");
    Serial.println("Redirected to: " + newUrl);
    http.end();

    // Follow redirect over HTTPS
    WiFiClientSecure client;
    client.setInsecure();
    HTTPClient https;
    https.begin(client, newUrl);
    https.addHeader("Content-Type", "application/json");
    https.addHeader("ngrok-skip-browser-warning", "true");
    code = https.POST(payload);
    Serial.println("HTTPS Redirect Code: " + String(code));
    https.end();
  } else {
    http.end();
  }

  return (code >= 200 && code < 300);
}

// Save failed reading to ESP32 flash memory
void saveToQueue(String timestamp, float weight) {
  File file = LittleFS.open(QUEUE_FILE, FILE_APPEND);
  if (!file) {
    Serial.println("Failed to open queue file for writing");
    return;
  }
  file.println(timestamp + "," + String(weight, 2));
  file.close();
  Serial.println("Saved offline: " + timestamp + " -> " + String(weight, 2));
}

// Upload all saved offline readings once connection returns
void flushQueue() {
  if (!LittleFS.exists(QUEUE_FILE) || WiFi.status() != WL_CONNECTED) return;

  File file = LittleFS.open(QUEUE_FILE, FILE_READ);
  if (!file || file.size() == 0) {
    if (file) file.close();
    return;
  }

  Serial.println("Flushing offline queue...");
  String remainingLines = "";
  bool allSent = true;

  while (file.available()) {
    String line = file.readStringUntil('\n');
    line.trim();
    if (line.length() == 0) continue;

    int commaIdx = line.indexOf(',');
    String ts = line.substring(0, commaIdx);
    float w = line.substring(commaIdx + 1).toFloat();

    if (allSent && sendToServer(ts, w)) {
      Serial.println("Flushed: " + line);
    } else {
      allSent = false;
      remainingLines += line + "\n";
    }
  }
  file.close();

  if (remainingLines.length() == 0) {
    LittleFS.remove(QUEUE_FILE);
    Serial.println("Offline queue completely cleared!");
  } else {
    File out = LittleFS.open(QUEUE_FILE, FILE_WRITE);
    out.print(remainingLines);
    out.close();
  }
}

void setup() {
  Serial.begin(115200);

  if (!LittleFS.begin(true)) {
    Serial.println("LittleFS mount failed!");
  }

  scale.begin(LOADCELL_DOUT_PIN, LOADCELL_SCK_PIN);
  scale.set_scale(calibration_factor);
  scale.tare();

  WiFi.begin(ssid, password);
  Serial.print("Connecting to Wi-Fi");
  unsigned long startAttempt = millis();
  while (WiFi.status() != WL_CONNECTED && millis() - startAttempt < 10000) {
    delay(500);
    Serial.print(".");
  }

  if (WiFi.status() == WL_CONNECTED) {
    Serial.println("\nConnected! IP: " + WiFi.localIP().toString());
    configTime(gmtOffset_sec, daylightOffset_sec, ntpServer);
    flushQueue();
  } else {
    Serial.println("\nStarting in OFFLINE mode.");
  }
}

void loop() {
  if (WiFi.status() != WL_CONNECTED) {
    WiFi.reconnect();
  }

  if (scale.is_ready()) {
    float weight = scale.get_units(5);
    String ts = getTimestamp();

    flushQueue();

    if (sendToServer(ts, weight)) {
      Serial.println("Sent live: " + ts + " -> " + String(weight, 2));
    } else {
      saveToQueue(ts, weight);
    }
  }

  delay(5000);
}
