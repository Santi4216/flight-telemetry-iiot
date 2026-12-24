// ESP32 + MPU6050: publishes roll and pitch in the project's JSON format.
//
// Board package: "esp32 by Espressif" 3.x. No extra libraries: the MQTT client
// comes with the board package. It is used instead of PubSubClient because that
// library publishes at QoS 0 only, and this pipeline relies on QoS 1.
//
// Wiring (3.3 V): VCC-3V3, GND-GND, SDA-GPIO21, SCL-GPIO22.
// Mounting: chip facing up, X arrow towards the nose (Y then points left).
// Signs match the database: roll > 0 is right wing down, pitch > 0 is nose up.

#include <WiFi.h>
#include <Wire.h>
#include <math.h>
#include <sys/time.h>
#include <time.h>

#include "mqtt_client.h"
#include "secrets.h"

constexpr uint8_t MPU_ADDRESS = 0x68;
constexpr float ACCEL_LSB_PER_G = 16384.0f;   // +-2 g range
constexpr float GYRO_LSB_PER_DPS = 131.0f;    // +-250 deg/s range
constexpr float GYRO_WEIGHT = 0.98f;          // complementary filter
constexpr uint32_t SAMPLE_US = 10000;         // read the sensor at 100 Hz
constexpr int SAMPLES_PER_MESSAGE = 20;       // publish at 5 Hz

struct Motion { float ax, ay, az, gx, gy; };

esp_mqtt_client_handle_t mqtt;
char flightId[48];
float roll = 0, pitch = 0;
float gyroBiasX = 0, gyroBiasY = 0;

void writeRegister(uint8_t reg, uint8_t value) {
  Wire.beginTransmission(MPU_ADDRESS);
  Wire.write(reg);
  Wire.write(value);
  Wire.endTransmission();
}

bool readMotion(Motion &m) {
  Wire.beginTransmission(MPU_ADDRESS);
  Wire.write(0x3B);  // ACCEL_XOUT_H; temperature sits between accel and gyro
  if (Wire.endTransmission(false) != 0) return false;
  if (Wire.requestFrom(MPU_ADDRESS, (uint8_t)14) != 14) return false;
  int16_t raw[7];
  for (int16_t &value : raw) {
    uint8_t high = Wire.read();
    uint8_t low = Wire.read();
    value = (int16_t)((high << 8) | low);
  }
  m = {raw[0] / ACCEL_LSB_PER_G, raw[1] / ACCEL_LSB_PER_G, raw[2] / ACCEL_LSB_PER_G,
       raw[4] / GYRO_LSB_PER_DPS, raw[5] / GYRO_LSB_PER_DPS};
  return true;
}

// Average the gyro while the board lies still.
void calibrateGyro() {
  int good = 0;
  for (int i = 0; i < 200; i++) {
    Motion m;
    if (readMotion(m)) {
      gyroBiasX += m.gx;
      gyroBiasY += m.gy;
      good++;
    }
    delay(5);
  }
  if (good > 0) {
    gyroBiasX /= good;
    gyroBiasY /= good;
  }
}

// The gyro is smooth but drifts; gravity is noisy but does not. Blend them.
// A Kalman filter can replace this function without touching the rest.
void updateAttitude(const Motion &m, float dt) {
  float accelRoll = atan2f(m.ay, m.az) * RAD_TO_DEG;
  float accelPitch = atan2f(m.ax, sqrtf(m.ay * m.ay + m.az * m.az)) * RAD_TO_DEG;
  roll = GYRO_WEIGHT * (roll + (m.gx - gyroBiasX) * dt) + (1 - GYRO_WEIGHT) * accelRoll;
  // With Y pointing left, a positive gyro Y rate lowers the nose: subtract it.
  pitch = GYRO_WEIGHT * (pitch - (m.gy - gyroBiasY) * dt) + (1 - GYRO_WEIGHT) * accelPitch;
}

void publishAttitude() {
  timeval now;
  gettimeofday(&now, nullptr);
  tm utc;
  gmtime_r(&now.tv_sec, &utc);
  char date[24];
  strftime(date, sizeof date, "%Y-%m-%dT%H:%M:%S", &utc);

  char json[256];
  int length = snprintf(json, sizeof json,
      "{\"timestamp\":\"%s.%03ld+00:00\",\"flight_id\":\"%s\",\"aircraft_id\":\"ESP32-01\","
      "\"aircraft_type\":\"BENCH\",\"source\":\"esp32\",\"roll_deg\":%.2f,\"pitch_deg\":%.2f}",
      date, (long)(now.tv_usec / 1000), flightId, roll, pitch);
  // enqueue() stores the message and returns at once; QoS 1 resends it if needed.
  esp_mqtt_client_enqueue(mqtt, "aircraft/telemetry", json, length, 1, 0, true);
}

void setup() {
  Serial.begin(115200);
  Wire.begin();
  Wire.setClock(400000);
  writeRegister(0x6B, 0x00);  // PWR_MGMT_1: leave sleep mode
  writeRegister(0x1A, 0x03);  // CONFIG: 44 Hz low-pass filter
  delay(100);
  Motion m;
  while (!readMotion(m)) {
    Serial.println("MPU6050 not found, check the wiring");
    delay(1000);
  }
  calibrateGyro();

  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
  while (WiFi.status() != WL_CONNECTED) delay(250);

  // The ingestor rejects samples without a real date, so wait for NTP.
  configTime(0, 0, "pool.ntp.org");
  while (time(nullptr) < 1700000000) delay(250);
  time_t started = time(nullptr);
  tm utc;
  gmtime_r(&started, &utc);
  strftime(flightId, sizeof flightId, "ESP32-01-%Y%m%dT%H%M%SZ", &utc);

  esp_mqtt_client_config_t config = {};
  config.broker.address.uri = MQTT_URI;
  config.credentials.username = MQTT_USER;
  config.credentials.authentication.password = MQTT_PASSWORD;
  mqtt = esp_mqtt_client_init(&config);
  esp_mqtt_client_start(mqtt);  // connects and reconnects in the background
  Serial.printf("publishing as %s\n", flightId);
}

void loop() {
  static uint32_t last = micros();
  static int count = 0;
  uint32_t now = micros();
  if (now - last < SAMPLE_US) return;
  float dt = (now - last) / 1e6f;
  last = now;

  Motion m;
  if (!readMotion(m)) return;
  updateAttitude(m, dt);
  if (++count >= SAMPLES_PER_MESSAGE) {
    count = 0;
    publishAttitude();
  }
}
