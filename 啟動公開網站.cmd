@echo off
setlocal
pushd "%~dp0" || exit /b 1
echo PUBLIC Quick Tunnel - anyone with the link can access this website.
echo Press Ctrl+C to stop sharing and close the server.
where cloudflared.exe >nul 2>&1
if errorlevel 1 (
    echo cloudflared.exe not found. Install Cloudflare Tunnel first.
    popd
    pause
    exit /b 1
)
set "runner=python"
where python.exe >nul 2>&1
if errorlevel 1 set "runner=py -3.12"
if not exist ".webcorner-deps\public-qr\qrcode\__init__.py" (
    %runner% -m pip install --disable-pip-version-check --only-binary=:all: --target .webcorner-deps/public-qr qrcode==8.2
    if errorlevel 1 echo QR unavailable. Use the URL printed below.
)
%runner% launch_website.py --ask-openfun-token --start-routing --public
set "result=%errorlevel%"
popd
if not "%result%"=="0" pause
exit /b %result%
