@echo off
rem ============================================================
rem  Workbench one-click launcher (pure ASCII - GBK console safe)
rem  Double click = start backend (if not running) + open browser
rem  Stop = stop-workbench.bat   First time = run install.bat
rem ============================================================
@setlocal
set ROOT=%~dp0
set LOGDIR=%ROOT%backend\logs
if not exist "%LOGDIR%" mkdir "%LOGDIR%"

rem ---- interpreter priority: backend\.venv > services\runtime\python > system python ----
set PYEXE=%ROOT%backend\.venv\Scripts\python.exe
if not exist "%PYEXE%" set PYEXE=%ROOT%services\runtime\python\python.exe
if not exist "%PYEXE%" set PYEXE=python

if "%PYEXE%"=="python" (
  where python >nul 2>&1
  if errorlevel 1 (
    echo [ERROR] No Python found. Run install.bat first.
    pause
    exit /b 1
  )
)

rem ---- frontend build check ----
if not exist "%ROOT%site\dist\index.html" (
  echo [WARN] site\dist not found - frontend not built. Run install.bat first.
)

rem ---- backend 9100 check (skip if already running) ----
netstat -ano | findstr ":9100" | findstr LISTENING >nul 2>&1
if errorlevel 1 (
  echo [START] backend on port 9100 ...
  start "wb-backend" /min /D "%ROOT%" cmd /c ""%PYEXE%" backend\api.py 1>>"%LOGDIR%\wb_run.log" 2>&1"
) else (
  echo [SKIP] backend already running
)

rem ---- wait until ready (max 40s) then open browser ----
set /a TRIES=0
:wait
if %TRIES% geq 20 goto open
timeout /t 2 /nobreak >nul
netstat -ano | findstr ":9100" | findstr LISTENING >nul 2>&1
if errorlevel 1 (
  set /a TRIES+=1
  goto wait
)
echo [READY] backend is up.
:open
start "" http://localhost:9100
exit
