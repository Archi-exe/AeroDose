/**
 * @file transport_wifi.cpp
 * @brief Wi-Fi station manager with exponential backoff, HTTP/HTTPS JSON uploads,
 *        two-way command parsing, and paused-mode /ping heartbeat.
 */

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

// Escape control characters, quotes, and backslashes so dynamic strings cannot break JSON
static String jsonEscape(const char* raw) {
  if (!raw) return "";
  String out;
  out.reserve(strlen(raw) + 4);
  for (const char* p = raw; *p; p++) {
    switch (*p) {
      case '\"': out += "\\\""; break;
      case '\\': out += "\\\\"; break;
      case '\b': out += "\\b";  break;
      case '\f': out += "\\f";  break;
      case '\n': out += "\\n";  break;
      case '\r': out += "\\r";  break;
      case '\t': out += "\\t";  break;
      default:
        if ((unsigned char)*p >= 0x20) out += *p;
        break;
    }
  }
  return out;
}

static String readingToJson(const Reading& r, uint32_t queueDepth, uint32_t droppedCount) {
  String s;
  s.reserve(320);
  s += "{";
  s += "\"schema_version\":3,";
  s += "\"aerochip_id\":\"" + jsonEscape(identityGetId()) + "\",";
  s += "\"cylinder_name\":\"" + jsonEscape(identityGetCylinderName()) + "\",";
  s += "\"fw_version\":\"" + jsonEscape(FW_VERSION) + "\",";
  s += "\"is_simulated\":" + String(r.is_simulated ? "true" : "false") + ",";
  s += "\"seq\":" + String(r.seq) + ",";
  s += "\"boot_count\":" + String(r.boot_count) + ",";
  s += "\"measured_at\":\"" + timeFormatIsoIst(r.unix_ts, r.time_synced) + "\",";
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

// Parse lightweight two-way commands from the server's JSON response
static void handleServerReply(const String& respBody) {
  if (respBody.length() == 0) return;

  if (respBody.indexOf("\"logging_enabled\":false") >= 0 ||
      respBody.indexOf("\"logging_enabled\": false") >= 0) {
    identitySetLoggingEnabled(false);
  } else if (respBody.indexOf("\"logging_enabled\":true") >= 0 ||
             respBody.indexOf("\"logging_enabled\": true") >= 0) {
    identitySetLoggingEnabled(true);
  }

  int cIdx = respBody.indexOf("\"cylinder_name\":\"");
  if (cIdx < 0) cIdx = respBody.indexOf("\"cylinder_name\": \"");
  if (cIdx >= 0) {
    int qStart = respBody.indexOf('"', cIdx + 16);
    int qEnd   = (qStart >= 0) ? respBody.indexOf('"', qStart + 1) : -1;
    if (qStart >= 0 && qEnd > qStart) {
      identitySetCylinderName(respBody.substring(qStart + 1, qEnd));
    }
  }

  // Non-destructive two-sided clock check: compare server_unix_ts with local NTP
  // WITHOUT forcibly overwriting the ESP32 clock (avoids jump artifacts).
  int tIdx = respBody.indexOf("\"server_unix_ts\":");
  if (tIdx >= 0) {
    int numStart = tIdx + 17;
    while (numStart < (int)respBody.length() && respBody[numStart] == ' ') numStart++;
    uint32_t serverTs = (uint32_t)strtoul(respBody.c_str() + numStart, nullptr, 10);
    bool synced = false;
    uint32_t localTs = timeGetTimestamp(synced);
    if (synced && serverTs > 0) {
      long drift = (long)serverTs - (long)localTs;
      if (labs(drift) > 30) {
        Serial.println("[TIME] WARN: clock drift vs server = " + String(drift) +
                       "s (observing only, not forcing clock jump)");
      }
    }
  }
}

static bool postWithClient(const String& url, const String& body,
                           int& outCode, String& outRedirect, String& outResp) {
  outCode = -1;
  outRedirect = "";
  outResp = "";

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
    } else {
      outResp = http.getString();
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
  if (outCode <= 0) {
    Serial.println("[WIFI] HTTP error: " + http.errorToString(outCode) + " | url=" + url);
  } else if (outCode == 301 || outCode == 302 || outCode == 307 || outCode == 308) {
    outRedirect = http.header("Location");
  } else {
    outResp = http.getString();
  }
  http.end();
  return true;
}

static TransportStatus postJson(const String& path, const String& body) {
  if (!wifiIsConnected()) return TRANSPORT_UNAVAILABLE;

  String url = String(SERVER_BASE_URL) + path;
  int code = -1;
  String redirectUrl, respBody;

  if (!postWithClient(url, body, code, redirectUrl, respBody)) {
    return TRANSPORT_FAILED;
  }

  if (redirectUrl.length() > 0) {
    Serial.println("[WIFI] Redirect " + String(code) + " -> " + redirectUrl);
    String unusedRedir;
    if (!postWithClient(redirectUrl, body, code, unusedRedir, respBody)) {
      return TRANSPORT_FAILED;
    }
  }

  if (code >= 200 && code < 300) {
    handleServerReply(respBody);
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

TransportStatus wifiPingServer() {
  if (!wifiIsConnected()) return TRANSPORT_UNAVAILABLE;
  String url = String(SERVER_BASE_URL) + ENDPOINT_PING + "?aerochip_id=" + String(identityGetId());

  HTTPClient http;
  http.setReuse(false);
  http.setTimeout(HTTP_TIMEOUT_MS);

  bool begun = false;
  WiFiClient plainClient;
  WiFiClientSecure secClient;
  if (url.startsWith("https://")) {
    if (TLS_SKIP_VERIFY) secClient.setInsecure();
    begun = http.begin(secClient, url);
  } else {
    begun = http.begin(plainClient, url);
  }
  if (!begun) return TRANSPORT_FAILED;

  http.addHeader("ngrok-skip-browser-warning", "true");
  if (identityHasKey()) http.addHeader("X-AeroChip-Key", identityGetKey());

  int code = http.GET();
  String resp = (code > 0) ? http.getString() : "";
  http.end();

  if (code >= 200 && code < 300) {
    handleServerReply(resp);
    return TRANSPORT_OK;
  }
  return TRANSPORT_FAILED;
}
