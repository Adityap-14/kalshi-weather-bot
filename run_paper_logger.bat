@echo off
REM $0 paper logger for the confluence gate. READ-ONLY: no Kalshi calls, no orders.
REM Runs nightly after the pipeline/nightly-summary, once the day's high is final.
set PYTHONIOENCODING=utf-8

cd /d "C:\Users\prabh\Downloads\Hackerthon\kalshi-bot"
"C:\Users\prabh\AppData\Local\Python\bin\python.exe" paper_logger.py >> "C:\Reports\paper_logger.run.log" 2>&1
