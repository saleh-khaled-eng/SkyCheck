// Login of this node on the Mosquitto broker. Placeholder copy for the submission.
// MQTT_PASS is filled in automatically by 3_dashboard/broker/make_passwords.py.
#pragma once
#define MQTT_NAME "YOUR-LAPTOP-NAME"   // Windows name of the laptop that runs the broker (found with mDNS)
#define MQTT_HOST "192.168.0.10"       // laptop IP, used only if the name is not found
#define MQTT_PORT 8883
#define MQTT_USER "motor_node"
#define MQTT_PASS "FILLED_BY_MAKE_PASSWORDS"
