@echo off
rem 导演工作台 · 一键打开（2026-11-30 定案：bat 启动，vbs 退役）
rem 双击 = 后端没起就拉起（最小化窗口），就绪后自动打开浏览器 http://localhost:9100
rem 已在跑则直接开浏览器。停止 = 退出工作台.bat。
@setlocal
chcp 65001 >nul
set ROOT=%~dp0
set LOGDIR=%ROOT%backend\logs
if not exist "%LOGDIR%" mkdir "%LOGDIR%"

rem 解释器优先级：backend\.venv（后端依赖齐全）> services\runtime\python（内嵌）> 系统 Python
set PYEXE=%ROOT%backend\.venv\Scripts\python.exe
if not exist "%PYEXE%" set PYEXE=%ROOT%services\runtime\python\python.exe
if not exist "%PYEXE%" set PYEXE=python

rem ---- 后端 9100 检查（已在跑则跳过）----
netstat -ano | findstr ":9100" | findstr LISTENING >nul 2>&1
if errorlevel 1 (
  echo [启动] 后端 9100 ...
  start "wb-backend" /min cmd /c "cd /d "%ROOT%" && ""%PYEXE%"" backend\api.py >> backend\logs\wb_run.log 2>&1"
) else (
  echo [跳过] 后端已在运行
)

rem ---- 等就绪（最多 40s）并打开浏览器 ----
set /a TRIES=0
:wait
if %TRIES% geq 20 goto open
timeout /t 2 /nobreak >nul
netstat -ano | findstr ":9100" | findstr LISTENING >nul 2>&1
if errorlevel 1 (
  set /a TRIES+=1
  goto wait
)
:open
start "" http://localhost:9100
exit
