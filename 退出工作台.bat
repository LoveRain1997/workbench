@echo off
rem ============================================================
rem  Workbench stop: kill backend listening on port 9100
rem  (pure ASCII - GBK console safe)
rem ============================================================
for /f "tokens=5" %%a in ('netstat -ano ^| findstr ":9100" ^| findstr LISTENING') do (
  echo Killing backend PID %%a ...
  taskkill /PID %%a /F >nul 2>&1
)
echo Workbench backend stopped.
pause
