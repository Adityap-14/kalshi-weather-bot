@echo off
REM Live Kalshi quote capture for the 2pm-qualifier. READ-ONLY (no orders).
REM Runs just before 19:00 UTC so the qualifier's <=20-min freshness gate passes.
set PYTHONIOENCODING=utf-8

cd /d "C:\Users\prabh\Downloads\Hackerthon\kalshi-bot"
"C:\Users\prabh\AppData\Local\Python\bin\python.exe" capture_2pm_quotes.py >> "C:\Reports\qualifier_2pm.run.log" 2>&1
