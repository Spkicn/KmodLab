@echo off
setlocal
if not defined KMODLAB_DISTRO set "KMODLAB_DISTRO=Ubuntu"
wsl.exe -d %KMODLAB_DISTRO% --cd "%~dp0." --exec python3 -m kmodlab %*
exit /b %errorlevel%
