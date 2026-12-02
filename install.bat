@echo off
rem ============================================================
rem  Workbench installer - one-time environment bootstrap
rem  (pure ASCII - GBK console safe)
rem
rem  What it does:
rem    [1/4] Seed local config from *.example templates (never overwrites real values)
rem    [2/4] Download portable Python 3.13 (npmmirror) + pip
rem          -> services\runtime\python\   (skipped if present)
rem    [3/4] pip install backend deps (tsinghua mirror)
rem    [4/4] npm install + build frontend  -> site\dist
rem
rem  After this, double-click the launcher bat and it just works.
rem  Usage: install.bat          (backend + frontend)
rem         install.bat desk     (also npm install desktop\ for exe packaging)
rem
rem  NOTE: media generation (image/video) needs ComfyUI. Default engine mode is
rem  comfyapi pointing at http://127.0.0.1:8188. Set up ComfyUI yourself, or
rem  switch config/engine-mode.yaml to local (bundled services, needs GPU).
rem ============================================================
@setlocal
cd /d "%~dp0"

set PYDIR=services\runtime\python
set PYEXE=%PYDIR%\python.exe
set PYVER=3.13.12
set PYZIP=python-%PYVER%-embed-amd64.zip
set PYURL=https://registry.npmmirror.com/-/binary/python/%PYVER%/%PYZIP%
set GETPIP=https://bootstrap.pypa.io/get-pip.py
set PIPMIRROR=https://pypi.tuna.tsinghua.edu.cn/simple
set NPMREG=https://registry.npmmirror.com

if not exist tmp mkdir tmp

rem ============ [1/4] seed local config from examples ============
echo [1/4] Preparing local config (example templates) ...
if not exist backend\config\llm.yaml if exist backend\config\llm.yaml.example (
  copy /Y backend\config\llm.yaml.example backend\config\llm.yaml >nul
  echo        created backend\config\llm.yaml - FILL IN your API key in Settings page.
)
if not exist config\engine-mode.yaml if exist config\engine-mode.yaml.example (
  copy /Y config\engine-mode.yaml.example config\engine-mode.yaml >nul
  echo        created config\engine-mode.yaml - comfyapi mode, edit if needed.
)
if not exist config\server-settings.yaml if exist config\server-settings.yaml.example (
  copy /Y config\server-settings.yaml.example config\server-settings.yaml >nul
)
if not exist backend\config\comfy-launcher\settings.yaml if exist backend\config\comfy-launcher\settings.yaml.example (
  copy /Y backend\config\comfy-launcher\settings.yaml.example backend\config\comfy-launcher\settings.yaml >nul
)

rem ============ [2/4] portable python ============
if exist "%PYEXE%" (
  echo [2/4] Python runtime found: %PYDIR% - skip download
) else (
  echo [2/4] Downloading portable Python %PYVER% ...
  powershell -NoProfile -ExecutionPolicy Bypass -Command ^
    "[Net.ServicePointManager]::SecurityProtocol=[Net.SecurityProtocolType]::Tls12; Invoke-WebRequest -Uri '%PYURL%' -OutFile 'tmp\py.zip'"
  if errorlevel 1 goto :dlfail
  echo [2/4] Extracting ...
  powershell -NoProfile -ExecutionPolicy Bypass -Command ^
    "Expand-Archive -Force 'tmp\py.zip' '%PYDIR%'"
  if errorlevel 1 goto :dlfail
  rem embedded dist blocks site-packages by default - enable them
  >> "%PYDIR%\python313._pth" echo .
  >> "%PYDIR%\python313._pth" echo Lib\site-packages
  >> "%PYDIR%\python313._pth" echo import site
  echo [2/4] Installing pip ...
  powershell -NoProfile -ExecutionPolicy Bypass -Command ^
    "[Net.ServicePointManager]::SecurityProtocol=[Net.SecurityProtocolType]::Tls12; Invoke-WebRequest -Uri '%GETPIP%' -OutFile 'tmp\get-pip.py'"
  if errorlevel 1 goto :dlfail
  "%PYEXE%" tmp\get-pip.py --no-warn-script-location -i %PIPMIRROR%
  if errorlevel 1 goto :dlfail
  del tmp\py.zip tmp\get-pip.py >nul 2>&1
  echo [2/4] Python %PYVER% ready.
)

rem ============ [3/4] backend deps ============
echo [3/4] Installing backend dependencies ...
"%PYEXE%" -m pip install -r backend\requirements.txt -i %PIPMIRROR%
if errorlevel 1 goto :fail

rem ============ [4/4] frontend build ============
echo [4/4] Building frontend ...
where node >nul 2>&1
if errorlevel 1 (
  echo [WARN] Node.js not found - frontend cannot be built.
  echo        Install Node.js LTS ^(https://nodejs.org^ or npmmirror binary^),
  echo        then run install.bat again.
  goto :done
)
pushd site
if not exist node_modules (
  echo [4/4] npm install ...
  call npm install --registry=%NPMREG%
  if errorlevel 1 popd & goto :fail
)
echo [4/4] npm run build ...
call npm run build
if errorlevel 1 popd & goto :fail
popd

rem ============ optional: desktop (Electron exe packaging) ============
if /i "%~1"=="desk" (
  echo [extra] Installing desktop shell deps ...
  pushd desktop
  if not exist node_modules call npm install --registry=%NPMREG%
  popd
)

:done
echo.
echo ============================================================
echo  DONE. Double-click the launcher bat to start.
echo  Note: image/video generation also needs the media services
echo  (image 8121 / video 8122) - configure them in Settings page.
echo ============================================================
pause
exit /b 0

:dlfail
echo.
echo [FAIL] Download failed. Check network / proxy and retry.
echo        ^(your HTTP_PROXY env may point to a dead proxy - try clearing it^)
pause
exit /b 1

:fail
echo.
echo [FAIL] Install failed - see messages above.
pause
exit /b 1
