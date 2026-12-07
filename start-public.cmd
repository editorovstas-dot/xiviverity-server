@echo off
setlocal
cd /d "%~dp0"
echo === XIVIVERITY: local server + free Cloudflare quick tunnel ===
echo.

netstat -ano | findstr /c:"LISTENING" | findstr ":3000" >nul
if %errorlevel%==0 (
  echo Port 3000 is already in use - using the server that is already running.
) else (
  echo Starting Python server on http://localhost:3000 ...
  start "XIVIVERITY server" python -u server.py
  ping -n 3 127.0.0.1 >nul
)

echo Starting Cloudflare tunnel ...
start "XIVIVERITY tunnel" cloudflared.exe tunnel --url http://localhost:3000 --no-autoupdate
echo.
echo Wait a few seconds, then look at the "XIVIVERITY tunnel" window:
echo the public address is the https://*.trycloudflare.com line.
echo Close both windows to stop the site.
echo.
pause
