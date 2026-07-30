@echo off
REM Lightweight fast-stop check. Runs every 2 min between full pipeline ticks.
REM Fires hard-stop / take-profit on price moves the main pipeline misses.

REM Load env vars from registry
for /f "skip=1 tokens=2*" %%a in ('reg query "HKCU\Environment" /v ANTHROPIC_API_KEY 2^>nul') do set ANTHROPIC_API_KEY=%%b
for /f "skip=1 tokens=2*" %%a in ('reg query "HKCU\Environment" /v KALSHI_API_KEY_ID 2^>nul') do set KALSHI_API_KEY_ID=%%b
for /f "skip=1 tokens=2*" %%a in ('reg query "HKCU\Environment" /v KALSHI_PRIVATE_KEY_PATH 2^>nul') do set KALSHI_PRIVATE_KEY_PATH=%%b
set PYTHONIOENCODING=utf-8

cd /d "C:\Users\prabh\Downloads\Hackerthon\kalshi-bot"
"C:\Users\prabh\AppData\Local\Python\bin\python.exe" fast_stop_check.py >> "C:\Reports\fast_stop.run.log" 2>&1
