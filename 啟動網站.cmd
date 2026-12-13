@echo off
setlocal
pushd "%~dp0" || exit /b 1
where python.exe >nul 2>&1
if errorlevel 1 (
    py -3.12 launch_website.py
) else (
    python launch_website.py
)
set "result=%errorlevel%"
popd
if not "%result%"=="0" pause
exit /b %result%
