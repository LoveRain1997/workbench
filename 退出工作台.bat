@echo off
rem 导演工作台 · 停止：结束占用 9100 的后端进程（配套 打开工作台.vbs）
chcp 65001 >nul
for /f "tokens=5" %%a in ('netstat -ano ^| findstr ":9100" ^| findstr LISTENING') do (
  echo 结束进程 %%a ...
  taskkill /PID %%a /F >nul 2>&1
)
echo 工作台已停止。
pause
