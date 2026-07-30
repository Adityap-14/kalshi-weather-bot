@echo off
REM Forward OOS accumulator for the 1-min-obs peak-detection lead. READ-ONLY ($0 paper).
REM Runs nightly; reconstructs newly-settled days' signals at real Kalshi asks, settles,
REM grows peak-signals.jsonl + peak-scoreboard.md. The one live lead from the investigation.
set PYTHONIOENCODING=utf-8

cd /d "C:\Users\prabh\Downloads\Hackerthon\kalshi-bot"
"C:\Users\prabh\AppData\Local\Python\bin\python.exe" peak_logger.py >> "C:\Reports\peak_logger.run.log" 2>&1
