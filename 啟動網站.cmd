@echo off
setlocal
pushd "%~dp0" || exit /b 1
if exist ".webcorner-deps\playwright" set "PYTHONPATH=%~dp0.webcorner-deps;%PYTHONPATH%"
where python.exe >nul 2>&1
if errorlevel 1 (
    py -3.12 launch_website.py --ask-openfun-token
) else (
    python launch_website.py --ask-openfun-token
)
set "result=%errorlevel%"
popd
if not "%result%"=="0" pause
exit /b %result%
