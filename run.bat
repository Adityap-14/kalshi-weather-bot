@echo off
title Purple Salmon Bot
cd /d C:\Users\prabh\Downloads\Hackerthon\kalshi-bot
set PY="C:\Users\prabh\AppData\Local\Python\bin\python.exe"

:menu
cls
echo.
echo  ====================================================
echo                  PURPLE SALMON BOT
echo  ====================================================
echo     1.  Run pipeline NOW   (grab PDF, decide, trade)
echo     2.  Status             (balance, positions, what's off)
echo     3.  Grab today's PDF   (from Slack)
echo     4.  Re-login to Slack  (run this if #3 fails)
echo     5.  Watchdog           (what's off right now)
echo     6.  Shadow scoreboard  (which strategy is winning)
echo     7.  Set up Telegram alerts  (one-time)
echo     0.  Exit
echo  ====================================================
echo.
set /p c=^>  Pick a number and press Enter:

if "%c%"=="1" ( echo. & %PY% pipeline.py & echo. & pause & goto menu )
if "%c%"=="2" ( echo. & %PY% status.py & echo. & %PY% position_watchdog.py & echo. & pause & goto menu )
if "%c%"=="3" ( echo. & %PY% slack_pdf_grabber.py & echo. & pause & goto menu )
if "%c%"=="4" ( echo. & %PY% slack_pdf_grabber.py --headed & echo. & pause & goto menu )
if "%c%"=="5" ( echo. & %PY% position_watchdog.py & echo. & pause & goto menu )
if "%c%"=="6" ( echo. & %PY% shadow_score.py & echo. & pause & goto menu )
if "%c%"=="7" goto tgsetup
if "%c%"=="0" exit
goto menu

:tgsetup
echo.
echo  First, in Telegram: create a bot with @BotFather, then open your
echo  new bot and send it any message (like "hi"). Then paste the token below.
echo.
set /p tok=Paste your bot token:
%PY% notify.py --setup %tok%
echo.
pause
goto menu
