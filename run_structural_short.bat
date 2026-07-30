@echo off
REM Structural Short forward logger. READ-ONLY (no orders, no auth).
REM Paper-sells cheap YES asks (2-20c) across calibration-scan leader series +
REM interior weather buckets; settles past signals vs public settlement.
REM Validated in-sample by tail-sell-report.md / structural-tail-sell-report.md.
set PYTHONIOENCODING=utf-8

cd /d "C:\Users\prabh\Downloads\Hackerthon\kalshi-bot"
"C:\Users\prabh\AppData\Local\Python\bin\python.exe" structural_short_logger.py >> "C:\Reports\structural_short.run.log" 2>&1
