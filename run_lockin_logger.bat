@echo off
REM Forward OOS accumulator for the LATE-GATED LOCK-IN signal. READ-ONLY ($0 paper).
REM Runs nightly; reconstructs newly-settled days' lock-in signals at real Kalshi asks,
REM settles, grows lockin-signals.jsonl + lockin-scoreboard.md. Tests whether a window
REM exists where the day's high is confirmed-locked yet the bucket is still cheap.
set PYTHONIOENCODING=utf-8

cd /d "C:\Users\prabh\Downloads\Hackerthon\kalshi-bot"
"C:\Users\prabh\AppData\Local\Python\bin\python.exe" lockin_logger.py >> "C:\Reports\lockin_logger.run.log" 2>&1
