@echo off
rem Double-click: starts the broker and the fog dashboard, then opens the page.
cd /d "%~dp0broker"
start "SkyCheck broker (Mosquitto)" "C:\Program Files\mosquitto\mosquitto.exe" -c mosquitto_lan.conf -v
cd /d "%~dp0"
start "SkyCheck fog dashboard" cmd /k python fog_dashboard.py
timeout /t 4 >nul
start http://localhost:5000
