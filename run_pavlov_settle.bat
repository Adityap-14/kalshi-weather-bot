@echo off
REM Nightly settlement of Pavlov Agent-tab forward picks vs Kalshi public
REM settlement. READ-ONLY. Runs after the day's highs are final.
set PYTHONIOENCODING=utf-8

cd /d "C:\Users\prabh\Downloads\Hackerthon\kalshi-bot"
"C:\Users\prabh\AppData\Local\Python\bin\python.exe" pavlov_agent_settle.py >> "C:\Reports\pavlov_agent_settle.run.log" 2>&1
"C:\Users\prabh\AppData\Local\Python\bin\python.exe" pavlov_favorite_leg.py >> "C:\Reports\pavlov_favorite_leg.run.log" 2>&1
