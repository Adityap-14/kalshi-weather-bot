@echo off
REM Model-free structural-mispricing scan across ALL open Kalshi markets. READ-ONLY.
REM Runs nightly; flags YES+NO arbs, real crossed books, and ME under/overrounds net
REM of fees, and grows market-gaps.jsonl so the persistence counter separates real
REM recurring gaps from one-off stale quotes. Passive monitor — arbs rarely fillable.
set PYTHONIOENCODING=utf-8

cd /d "C:\Users\prabh\Downloads\Hackerthon\kalshi-bot"
"C:\Users\prabh\AppData\Local\Python\bin\python.exe" market_scanner.py >> "C:\Reports\market_scanner.run.log" 2>&1
