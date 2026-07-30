@echo off
REM Watch the maker-probe order; Telegram-ping on fill. READ-ONLY vs Kalshi.
set PYTHONIOENCODING=utf-8
cd /d "C:\Users\prabh\Downloads\Hackerthon\kalshi-bot"
"C:\Users\prabh\AppData\Local\Python\bin\python.exe" maker_probe_watch.py >> "C:\Reports\maker_watch.run.log" 2>&1
