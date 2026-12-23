@echo off
where py >nul 2>nul
if %errorlevel%==0 (
  py -3 -u "%~dp0cookie_sync_host.py"
) else (
  python -u "%~dp0cookie_sync_host.py"
)
