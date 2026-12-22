"""Make the broker logins once. Random passwords, nothing typed by hand.

Writes  passwords              hashed, read by Mosquitto
        ../.env                logins of the laptop apps + dashboard login (keeps TB_TOKEN)
        motor_node's include/mqtt_secrets.h   (MQTT_PASS line)
All of them are git-ignored. Run again = new passwords, so re-flash the ESP32 after it.
"""
import pathlib, re, secrets, subprocess

HERE = pathlib.Path(__file__).resolve().parent
MP = r"C:\Program Files\mosquitto\mosquitto_passwd.exe"
pw = {u: secrets.token_hex(8) for u in ("fog", "motor_node", "weather_node", "fc_bridge")}

f = HERE / "passwords"
f.write_text("".join(f"{u}:{p}\n" for u, p in pw.items()))
subprocess.run([MP, "-U", str(f)], check=True)          # replaces plain text by hashes

env = HERE.parent / ".env"
old = dict(l.split("=", 1) for l in env.read_text().splitlines() if "=" in l) if env.exists() else {}
old.update(MQTT_USER="fog", MQTT_PASS=pw["fog"], MQTT_PASS_WEATHER=pw["weather_node"], MQTT_PASS_FC=pw["fc_bridge"])
old.setdefault("TB_TOKEN", "")
old.setdefault("DASH_USER", "skycheck")
old.setdefault("DASH_PASS", secrets.token_urlsafe(9))   # change it in .env if you like
old.setdefault("DASH_SECRET", secrets.token_hex(32))
env.write_text("".join(f"{k}={v}\n" for k, v in old.items()))

h = HERE.parents[1] / "1_sensor_node/motor_node/include/mqtt_secrets.h"
h.write_text(re.sub(r'(#define MQTT_PASS\s+)".*"', rf'\g<1>"{pw["motor_node"]}"', h.read_text()))
print("done: passwords, .env, mqtt_secrets.h")
