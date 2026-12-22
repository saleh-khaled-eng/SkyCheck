# edge-vibration — Node 1 (on the drone)

ESP32-S3 + 4 × MPU6050 (GY-521), one under each motor.
- 2 I2C buses, addresses 0x68 / 0x69 (AD0 low/high) → 4 sensors.
- Sample ~1 kHz, FFT, send RMS + 1x / 2x peaks per motor.
- Publishes `skycheck/vib/features` (and `skycheck/vib/raw` for data collection).
- Wi-Fi + MQTT/TLS credentials go in `secrets.h` (ignored). Commit `secrets.example.h`.

Tasks: Vibration node, Data collection.
