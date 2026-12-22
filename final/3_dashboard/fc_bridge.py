"""SPARE bridge between the Pixhawk (USB, MAVLink) and MQTT. Normally the ESP32 does this job
over TELEM2 (motor_node/include/telem2.h). Use this only if TELEM2 is not working: it stops
by itself when it hears the ESP32 doing the job, so a motor never gets two commands.

  out  skycheck/fc/power   {"voltage","current","cells"} twice a second
  out  skycheck/fc/motor   answer to a motor command {"motor","ok","error"}
  in   skycheck/cmd/motor  {"motor":"1".."4","pct":15,"secs":7}  or  {"stop":true}

Motor rules (checked here, next to the hardware, whoever sends the command):
disarmed only, ONE motor at a time, at most 20 % throttle and 8 s, battery above 3.4 V per cell.
The Pixhawk stops the motor by itself after the given time, also if this program dies.

python fc_bridge.py [cells]     Cells are guessed when a battery is connected: above 12.75 V it
must be a 4S (a full 3S is 12.6 V). An almost empty 4S (under 3.2 V per cell) looks like a 3S,
so for such a pack give the number yourself."""
import json, os, queue, sys, time
import paho.mqtt.client as mqtt
import serial.tools.list_ports as lp
from pymavlink import mavutil
import config

M = mavutil.mavlink
MAX_PCT, MAX_S, CELL_STOP_V = 20, 8, 3.4
ORDER = {"1": 1, "4": 2, "2": 3, "3": 4}         # SkyCheck motor -> Pixhawk test order (A,B,C,D)
VIDS = {0x26AC, 0x1209, 0x2DAE, 0x0483}          # Pixhawk / ArduPilot USB ids
given = int(sys.argv[1]) if len(sys.argv) > 1 else 0
todo = queue.Queue()


def say(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def on_message(c, u, m):
    try:
        if m.topic.endswith("/power"):
            if json.loads(m.payload).get("src") == "telem2":
                say("the ESP32 already does this over TELEM2, closing")
                c.disconnect(); os._exit(0)
            return
        if not m.retain:                         # an old stored command must never spin a motor
            todo.put((time.time(), dict(json.loads(m.payload))))
    except (ValueError, TypeError):
        say("bad command ignored")


def on_connect(c, *a):
    c.publish("skycheck/node/fc_bridge/status", "online", 1, True)
    c.subscribe([("skycheck/cmd/motor", 1), ("skycheck/fc/power", 0)])


q = config.secure(mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="fc_bridge"),
                  "fc_bridge", config._env("MQTT_PASS_FC", ""))
q.will_set("skycheck/node/fc_bridge/status", "offline", 1, True)
q.on_connect, q.on_message = on_connect, on_message


def reply(motor, error=None):
    say("motor", motor, "REFUSED: " + error if error else "started")
    q.publish("skycheck/fc/motor", json.dumps({"motor": motor, "ok": not error, "error": error}), 1)


def serve(px):
    def command(cmd, *p):
        px.mav.command_long_send(px.target_system, 1, cmd, 0, *(list(p) + [0] * (7 - len(p))))

    def stop():
        for n in range(1, 5):
            command(M.MAV_CMD_DO_MOTOR_TEST, n, 0, 0, 0, 1)

    command(M.MAV_CMD_SET_MESSAGE_INTERVAL, M.MAVLINK_MSG_ID_SYS_STATUS, 200000)
    cells, volt, armed, connected = given or 3, 0, True, False
    busy_until, waiting, last, seen = 0, None, 0, time.time()
    while True:
        while not todo.empty():
            sent, c = todo.get()
            if c.get("stop"):
                stop(); busy_until, waiting = 0, None
                continue
            motor, now = str(c.get("motor")), time.time()
            try:
                pct, secs = float(c["pct"]), float(c["secs"])
            except (KeyError, TypeError, ValueError):
                pct = secs = -1
            error = ("bad motor number" if motor not in ORDER else
                     f"throttle must be 1-{MAX_PCT} %" if not 1 <= pct <= MAX_PCT else
                     f"time must be 1-{MAX_S} s" if not 1 <= secs <= MAX_S else
                     "command too old" if now - sent > 2 else
                     "no battery connected" if volt < 3 else
                     f"battery too low ({volt:.1f} V)" if volt < CELL_STOP_V * cells else
                     "the Pixhawk is armed" if armed else
                     "another motor is still running" if now < busy_until else None)
            if error:
                reply(motor, error)
                continue
            command(M.MAV_CMD_DO_MOTOR_TEST, ORDER[motor], 0, pct, secs, 1)
            busy_until, waiting = now + secs + 0.5, (motor, now)
        x = px.recv_match(type=["SYS_STATUS", "HEARTBEAT", "COMMAND_ACK"], blocking=True, timeout=0.1)
        now = time.time()
        if waiting and now - waiting[1] > 3:
            stop(); reply(waiting[0], "no answer from the Pixhawk"); busy_until, waiting = 0, None
        if not x:
            if now - seen > 5:
                raise OSError("no data")
            continue
        seen, kind = now, x.get_type()
        if kind == "HEARTBEAT":
            if x.get_srcComponent() == 1:
                armed = bool(x.base_mode & M.MAV_MODE_FLAG_SAFETY_ARMED)
        elif kind == "COMMAND_ACK":
            if waiting and x.command == M.MAV_CMD_DO_MOTOR_TEST:
                reply(waiting[0], None if x.result == 0 else f"Pixhawk refused (result {x.result})")
                if x.result:
                    busy_until = 0
                waiting = None
        else:
            volt, amp = x.voltage_battery / 1000, x.current_battery / 100
            if volt < 3:                         # USB power only
                if connected or not last:
                    say("no battery connected")
                connected, last = False, now
                continue
            if not connected:
                connected, last = True, 0
                cells = given or (4 if volt > 12.75 else 3)
                say(f"battery connected: {cells}S")
            if now < busy_until and volt < CELL_STOP_V * cells:
                stop(); say(f"STOP, battery too low: {volt:.2f} V")
            q.publish("skycheck/fc/power", json.dumps(
                {"voltage": round(volt, 2), "current": round(amp, 2), "cells": cells}))
            if now - last > 30:
                say(f"{volt:.2f} V = {volt/cells:.2f} V/cell   {amp:.2f} A"); last = now


if __name__ == "__main__":
    q.connect(config.MQTT_HOST, config.MQTT_PORT); q.loop_start()
    say("waiting for the Pixhawk on USB")
    while True:
        port = next((p.device for p in lp.comports() if p.vid in VIDS), None)
        px = None
        try:
            if port:
                px = mavutil.mavlink_connection(port, baud=115200)
                if px.wait_heartbeat(timeout=10):
                    say("Pixhawk on", port)
                    serve(px)
        except Exception as e:
            say("lost:", type(e).__name__, e)
        if px:
            px.close()
        time.sleep(1)
