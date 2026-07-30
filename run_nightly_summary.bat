@echo off
"C:\Users\prabh\AppData\Local\Python\bin\python.exe" "C:\Users\prabh\Downloads\Hackerthon\kalshi-bot\summarize_pdf.py" >> "C:\Reports\summary.run.log" 2>&1
"C:\Users\prabh\AppData\Local\Python\bin\python.exe" "C:\Users\prabh\Downloads\Hackerthon\kalshi-bot\prune_old_data.py" >> "C:\Reports\summary.run.log" 2>&1
"C:\Users\prabh\AppData\Local\Python\bin\python.exe" "C:\Users\prabh\Downloads\Hackerthon\kalshi-bot\daily_recap.py" >> "C:\Reports\summary.run.log" 2>&1
