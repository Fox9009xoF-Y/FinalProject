@echo off
setlocal
pushd "%~dp0" || exit /b 1
set "PYTHONPATH=%CD%;%PYTHONPATH%"
where python.exe >nul 2>&1
if errorlevel 1 (
    py -3.12 tests\live_trip_check.py
) else (
    python tests\live_trip_check.py
)
if errorlevel 1 pause
popd
