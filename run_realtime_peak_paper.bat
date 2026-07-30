@echo off
REM TRUE real-time paper test of the peak signal on the free api.weather.gov feed.
REM READ-ONLY ($0) - fires the base detector on live obs, logs live Kalshi asks.
REM This is the funding gate: degraded-feed sim passed 6/12 (+4.5c vs +4.9c base).
set PYTHONIOENCODING=utf-8

cd /d "C:\Users\prabh\Downloads\Hackerthon\kalshi-bot"
"C:\Users\prabh\AppData\Local\Python\bin\python.exe" realtime_peak_paper.py >> "C:\Reports\realtime_peak_paper.run.log" 2>&1
