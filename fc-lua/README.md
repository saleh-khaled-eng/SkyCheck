# fc-lua — ArduPilot arming lock

Lua script on the flight controller: blocks arming until fog sends READY for the current run.
Test in ArduPilot SITL before the drone arrives.
Other flight controllers: fallback = status message + disarm from fog.

Tasks: Motor lock.
