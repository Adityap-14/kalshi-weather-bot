@echo off
REM Pavlov Agent-tab scan capture + forward log. READ-ONLY (no orders).
REM Source of record moved from Slack PDF / POSITIONS cards to the PAVLOV AGENT
REM chat tab's "Scan Live Weather" report. Runs fairly often across the trading
REM window; each run appends a timestamped snapshot to the day's ledger.
set PYTHONIOENCODING=utf-8

cd /d "C:\Users\prabh\Downloads\Hackerthon\kalshi-bot"
REM 7/5: site redesign removed the PAVLOV AGENT tab -> new card-UI scraper (same outputs).
"C:\Users\prabh\AppData\Local\Python\bin\python.exe" pavlov_weather_scraper.py >> "C:\Reports\pavlov_agent.run.log" 2>&1
