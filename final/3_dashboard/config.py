"""SkyCheck fog/dashboard settings.

Every value can be overridden with an environment variable of the same name,
so secrets (passwords, ThingsBoard token) never go into git.
The thresholds are STARTING values for the first demo; tune them from the
baseline data you record on the real drone and state the final values in the report.
"""
import os


def _load_env_file():
    """Read the git-ignored .env next to this file (MQTT_PASS, TB_TOKEN)."""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            for line in f:
                k, _, v = line.strip().partition("=")
                if v and not k.startswith("#"):
                    os.environ.setdefault(k, v)


_load_env_file()


def _env(name, default, cast=str):
    v = os.environ.get(name)
    return cast(v) if v not in (None, "") else default


# ---- MQTT broker (Mosquitto on the laptop) ---------------------------------
MQTT_HOST = _env("MQTT_HOST", "localhost")
# The fog runs on the SAME laptop as the broker, so it uses port 1883, which listens on
# 127.0.0.1 only (nothing leaves the laptop). Every other device must use 8883 = TLS.
# (TLS to localhost also fails here: Norton replaces the certificate on this laptop.)
MQTT_PORT = _env("MQTT_PORT", 1883, int)
MQTT_USER = _env("MQTT_USER", "fog")
MQTT_PASS = _env("MQTT_PASS", "")
MQTT_CA_FILE = _env("MQTT_CA_FILE", os.path.join(   # our CA: proves the broker is really ours
    os.path.dirname(os.path.abspath(__file__)), "broker", "certs", "ca.crt"))
TOPIC_ROOT = "skycheck"


def secure(client, user=None, password=None):
    """Give a paho client its login, and TLS (certificate + host name check) on port 8883."""
    client.username_pw_set(user or MQTT_USER, password or MQTT_PASS)
    if MQTT_PORT == 8883:
        client.tls_set(ca_certs=MQTT_CA_FILE)
    return client


# ---- Dashboard login (both values live in .env, never in the code) -----------
DASH_USER = _env("DASH_USER", "skycheck")
DASH_PASS = _env("DASH_PASS", "")
DASH_SECRET = _env("DASH_SECRET", "")             # signs the session cookie

# ---- HTTP dashboard ----------------------------------------------------------
HTTP_HOST = _env("HTTP_HOST", "127.0.0.1")       # this laptop only
HTTP_PORT = _env("HTTP_PORT", 5000, int)
DB_PATH = _env("DB_PATH", "skycheck.db")

# ---- ThingsBoard Cloud (HTTPS device API) -----------------------------------
# Leave empty to run without the cloud copy.
TB_HOST = _env("TB_HOST", "https://thingsboard.cloud")
TB_TOKEN = _env("TB_TOKEN", "")

# ---- Pixhawk after a check ----------------------------------------------------
# The verdict text always goes to Mission Planner. ARM_LOCK=1 also blocks arming after NOT READY,
# until a check passes, "Allow arming" is pressed, or the Pixhawk restarts (see telem2.h).
ARM_LOCK = _env("ARM_LOCK", 0, int)

# ---- Freshness / fail-safe ----------------------------------------------------
MAX_DATA_AGE_S = _env("MAX_DATA_AGE_S", 30, int)      # older weather/power data -> NOT READY
READY_VALID_S = _env("READY_VALID_S", 600, int)       # a READY expires after 10 minutes

# ---- Motor health (Method A: rules + baseline + peer comparison) -------------
# Peer deviation = |RMS_i - median(RMS of the other motors)| / median.
# Four levels, idea borrowed from ISO 20816 zones A-D (values are ours, not ISO's).
# Below this a motor is "not running". Measured 11 Dec 2026 (props off): motors off gives
# 0.004-0.008 g, the weakest motor at 15 % gives 0.067 g.
MIN_RUN_RMS = _env("MIN_RUN_RMS", 0.02, float)
# One-by-one check: each motor is spun alone and compared with ITS OWN healthy baseline.
# The frame carries the vibration, so all 4 sensors are used and the largest rise counts.
# Measured 11 Dec 2026 (15 %, props off): healthy runs stay under 1.3 times the baseline,
# tape on one motor gives more than 20 times. The limits between are our choice.
RATIO_LEVELS = [1.3, 1.6, 2.0]        # <1.3 A, 1.3-1.6 B, 1.6-2 C, >2 D
RATIO_LOW = 0.5                       # own vibration under half of normal -> C (weak motor?)
MOTOR_SEQUENCE = _env("MOTOR_SEQUENCE", 1, int)       # 0 = old way, for simulator.py
MOTOR_TEST_PCT = _env("MOTOR_TEST_PCT", 15, int)      # fc_bridge.py never allows more than 20
MOTOR_TEST_S = 7                      # each motor stops by itself after this time
# Peer rule, used only when MOTOR_SEQUENCE = 0 (all motors measured together):
PEER_LEVELS = [0.15, 0.30, 0.50]      # <15% A, 15-30% B, 30-50% C, >50% D
# Baseline z-score = (RMS - baseline mean) / baseline std  (NIST 3-sigma idea)
Z_LEVELS = [2.0, 3.0, 4.0]            # <2 A, 2-3 B, 3-4 C, >4 D
CAUTION_LEVEL = "B"                   # a motor at B -> CAUTION
NOT_READY_LEVEL = "C"                 # any motor at C or D -> NOT READY
BASELINE_MIN_CHECKS = 10              # checks needed to save a baseline

# ---- Weather service: wind, which we have no sensor for ----------------------
# Open-Meteo, free for non-commercial use, no account. Data CC BY 4.0: "Weather data by
# Open-Meteo.com". Only these rounded coordinates (Dhahran) are sent. It is a weather MODEL for
# an area of some kilometres, not a measurement beside the drone.
WEATHER_LAT, WEATHER_LON = _env("WEATHER_LAT", 26.3, float), _env("WEATHER_LON", 50.1, float)
WEATHER_EVERY_S = 600
WIND_MAX_AGE_S = 3600                 # the service itself updates every 15 minutes
# Forecast for the "safe flying window" card (same request, hourly values). The window uses the
# same limits as the check: wind and gusts <= WIND_MAX_MS, TEMP_MIN_C <= temperature <= TEMP_MAX_C.
# Advisory only: it is shown on the dashboard and sent to the cloud, it never blocks a check.
FORECAST_HOURS = _env("FORECAST_HOURS", 12, int)

MIC_MAX_DB = -25.0                    # motors give about -50 dBFS; louder than this = broken signal

# ---- Weather limits (set from the drone / battery specs you use) ------------
TEMP_MIN_C = _env("TEMP_MIN_C", 0.0, float)
TEMP_MAX_C = _env("TEMP_MAX_C", 45.0, float)
HUMIDITY_MAX = _env("HUMIDITY_MAX", 90.0, float)      # condensation risk
WIND_MAX_MS = _env("WIND_MAX_MS", 10.0, float)

# ---- Battery (3S LiPo via the Pixhawk power module) --------------------------
CELLS = _env("CELLS", 3, int)                        # 3 for the 3S pack, 4 for the 4S pack
CELL_MIN_V = _env("CELL_MIN_V", 3.7, float)           # pre-flight minimum per cell

# Nodes that must be online (each sends 'online' retained + 'offline' Last Will
# on skycheck/node/<name>/status)
EXPECTED_NODES = _env("EXPECTED_NODES", "motor_node,weather_api").split(",")

# Motors that are tested. Default all four. While the 2 rear ESCs are being
# replaced, run with  $env:ACTIVE_MOTORS="1,3"  (the two front motors).
ACTIVE_MOTORS = [m.strip() for m in _env("ACTIVE_MOTORS", "1,2,3,4").split(",") if m.strip()]

# Edge data reduction shown on the dashboard: what one test would cost in raw
# samples if the ESP32 sent everything instead of computing features on board.
# 4 MPU-6050 x 1000 Hz x 3 axes x 2 bytes x TEST_SECONDS (overridden by the
# node's own "raw_bytes" field when it sends one).
RAW_BYTES_PER_MOTOR_S = 1000 * 3 * 2
TEST_SECONDS = _env("TEST_SECONDS", 5, int)
