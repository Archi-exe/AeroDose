#include "transport_wifi.h"
#include "config.h"
#include "device_identity.h"
#include "time_sync.h"
#include <WiFi.h>
#include <WiFiClient.h>
#include <WiFiClientSecure.h>
#include <HTTPClient.h>

static bool          g_simOutage     = false;
static bool          g_wasConnected  = false;
static unsigned long g_lastRetryMs   = 0;
static unsigned long g_backoffMs     = WIFI_RETRY_MIN_MS;

static String readingToJson(const Reading& r, uint32_t queueDepth, uint32_t droppedCount) {
  String s;
  s.reserve(320);
  s += "{";
  s += "\"schema_version\":3,";
  s += "\"aerochip_id\":\"" + String(identityGetId()) + "\",";
  s += "\"cylinder_name\":\"" + String(identityGetCylinderName()) + "\",";
  s += "\"fw_version\":\"" + String(FW_VERSION) + "\",";
  s += "\"is_simulated\":" + String(r.is_simulated ? "true" : "false") + ",";
  s += "\"seq\":" + String(r.seq) + ",";
  s += "\"boot_count\":" + String(r.boot_count) + ",";
  s += "\"measured_at\":\"" + timeFormatIsoUtc(r.unix_ts, r.time_synced) + "\",";
  s += "\"time_synced\":" + String(r.time_synced ? "true" : "false") + ",";
  if (r.time_synced) {
    s += "\"unix_ts\":" + String(r.unix_ts) + ",";
  } else {
    s += "\"unix_ts\":null,";
  }
  s += "\"gross_mass_kg\":" + String(r.gross_mass_kg, 2) + ",";
  if (r.sample_spread_kg >= 0.0f) {
    s += "\"sample_spread_kg\":" + String(r.sample_spread_kg, 3) + ",";
  } else {
    s += "\"sample_spread_kg\":null,";
  }
  s += "\"quality\":\"" + String(qualityToString(r.quality)) + "\",";
  s += "\"source\":\"" + String(r.replayed ? "replayed" : "live") + "\",";
  s += "\"transport\":\"wifi\",";
  if (r.rssi_dbm < 0) {
    s += "\"rssi_dbm\":" + String(r.rssi_dbm) + ",";
  } else {
    s += "\"rssi_dbm\":null,";
  }
  s += "\"queue_depth\":" + String(queueDepth) + ",";
  s += "\"dropped_count\":" + String(droppedCount);
  s += "}";
  return s;
}

static bool postWithClient(const String& url, const String& body, int& outCode, String& outRedirect) {
  outCode = -1;
  outRedirect = "";

  const char* headers[] = {"Location"};
  bool isHttps = url.startsWith("https://");

  HTTPClient http;
  http.setReuse(false);

  if (isHttps) {
    WiFiClientSecure secClient;
    if (TLS_SKIP_VERIFY) secClient.setInsecure();
    if (!http.begin(secClient, url)) {
      Serial.println("[WIFI] HTTPS begin failed for: " + url);
      return false;
    }
    http.collectHeaders(headers, 1);
    http.addHeader("Content-Type", "application/json");
    http.addHeader("ngrok-skip-browser-warning", "true");
    if (identityHasKey()) {
      http.addHeader("X-AeroChip-Key", identityGetKey());
    }
    http.setTimeout(HTTP_TIMEOUT_MS);
    outCode = http.POST(body);
    if (outCode <= 0) {
      char tlsErr[128] = {0};
      int tlsCode = secClient.lastError(tlsErr, sizeof(tlsErr));
      Serial.println("[WIFI] HTTPS error: " + http.errorToString(outCode) +
                     " | tls=" + String(tlsCode) + " (" + String(tlsErr) + ")" +
                     " | url=" + url);
    } else if (outCode == 301 || outCode == 302 || outCode == 307 || outCode == 308) {
      outRedirect = http.header("Location");
    }
    http.end();
    return true;
  }

  WiFiClient plainClient;
  if (!http.begin(plainClient, url)) {
    Serial.println("[WIFI] HTTP begin failed for: " + url);
    return false;
  }
  http.collectHeaders(headers, 1);
  http.addHeader("Content-Type", "application/json");
  http.addHeader("ngrok-skip-browser-warning", "true");
  if (identityHasKey()) {
    http.addHeader("X-AeroChip-Key", identityGetKey());
  }
  http.setTimeout(HTTP_TIMEOUT_MS);
  outCode = http.POST(body);
  if (outCode == 301 || outCode == 302 || outCode == 307 || outCode == 308) {
    outRedirect = http.header("Location");
  }
  http.end();
  return true;
}

static TransportStatus postJson(const String& path, const String& body) {
  if (!wifiIsConnected()) return TRANSPORT_UNAVAILABLE;

  String url = String(SERVER_BASE_URL) + path;
  int code = -1;
  String redirectUrl;

  if (!postWithClient(url, body, code, redirectUrl)) {
    return TRANSPORT_FAILED;
  }

  // Follow one redirect (e.g., if user sets http:// ngrok URL -> https://)
  if (redirectUrl.length() > 0) {
    Serial.println("[WIFI] Redirect " + String(code) + " -> " + redirectUrl);
    String unused;
    if (!postWithClient(redirectUrl, body, code, unused)) {
      return TRANSPORT_FAILED;
    }
  }

  if (code >= 200 && code < 300) {
    return TRANSPORT_OK;
  }

  Serial.println("[WIFI] POST " + path + " failed -> HTTP " + String(code));
  return TRANSPORT_FAILED;
}

void wifiInit() {
  WiFi.mode(WIFI_STA);
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
  Serial.print("[WIFI] Connecting to ");
  Serial.print(WIFI_SSID);

  unsigned long start = millis();
  while (WiFi.status() != WL_CONNECTED && millis() - start < 10000) {
    delay(300);
    Serial.print(".");
  }
  Serial.println();

  if (WiFi.status() == WL_CONNECTED) {
    g_wasConnected = true;
    Serial.println("[WIFI] Connected! IP=" + WiFi.localIP().toString() +
                   " | RSSI=" + String(WiFi.RSSI()) + " dBm");
  } else {
    g_wasConnected = false;
    g_lastRetryMs = millis();
    Serial.println("[WIFI] Not connected yet — will retry with backoff & buffer offline.");
  }
}

void wifiPoll(bool simulateOutage) {
  g_simOutage = simulateOutage;
  if (g_simOutage) return;

  if (WiFi.status() == WL_CONNECTED) {
    if (!g_wasConnected) {
      g_wasConnected = true;
      g_backoffMs = WIFI_RETRY_MIN_MS;
      Serial.println("[WIFI] Reconnected! IP=" + WiFi.localIP().toString() +
                     " | RSSI=" + String(WiFi.RSSI()) + " dBm");
    }
    return;
  }

  g_wasConnected = false;
  unsigned long now = millis();
  if (now - g_lastRetryMs >= g_backoffMs) {
    Serial.println("[WIFI] Reconnect attempt (next backoff=" +
                   String(g_backoffMs / 1000) + "s)...");
    WiFi.disconnect();
    WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
    g_lastRetryMs = now;
    g_backoffMs *= 2;
    if (g_backoffMs > WIFI_RETRY_MAX_MS) g_backoffMs = WIFI_RETRY_MAX_MS;
  }
}

bool wifiIsConnected() {
  return (!g_simOutage) && (WiFi.status() == WL_CONNECTED);
}

int8_t wifiGetRssi() {
  if (!wifiIsConnected()) return 0;
  int r = WiFi.RSSI();
  if (r < -127) r = -127;
  if (r >= 0) r = -1;
  return (int8_t)r;
}

TransportStatus wifiSendSingle(const Reading& r, uint32_t queueDepth, uint32_t droppedCount) {
  String body = readingToJson(r, queueDepth, droppedCount);
  return postJson(ENDPOINT_SINGLE, body);
}

TransportStatus wifiSendBatch(const Reading* batch, uint8_t count,
                              uint32_t queueDepthAfter, uint32_t droppedCount) {
  if (count == 0) return TRANSPORT_OK;
  if (!wifiIsConnected()) return TRANSPORT_UNAVAILABLE;

  String body;
  body.reserve(count * 320 + 64);
  body += "{\"aerochip_id\":\"" + String(identityGetId()) + "\",\"records\":[";
  for (uint8_t i = 0; i < count; i++) {
    if (i > 0) body += ",";
    body += readingToJson(batch[i], queueDepthAfter, droppedCount);
  }
  body += "]}";
  return postJson(ENDPOINT_BATCH, body);
}
