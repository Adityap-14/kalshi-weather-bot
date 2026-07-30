@echo off
REM 2pm-Qualifier forward log + backtest. READ-ONLY (no orders).
REM Reconstructs each day's "watch AM, enter in-box + <90c box at 2pm CDT, hold" picks
REM from the pipeline's logged intraday history and settles vs pavlov-agent-settled.
set PYTHONIOENCODING=utf-8

cd /d "C:\Users\prabh\Downloads\Hackerthon\kalshi-bot"
"C:\Users\prabh\AppData\Local\Python\bin\python.exe" qualifier_2pm.py >> "C:\Reports\qualifier_2pm.run.log" 2>&1
