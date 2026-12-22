# edge-sound — Node 2 (ground station)

ESP32-S3 + INMP441 I2S mic, start button, RGB LED, buzzer.
- Sound FFT, overall level, blade-pass frequency and harmonics.
- Publishes `skycheck/snd/features`, `skycheck/cmd/start`.
- Subscribes `skycheck/decision` → LED / buzzer.

Tasks: Ground station node.
