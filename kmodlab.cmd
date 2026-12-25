@echo off
setlocal
if not defined KMODLAB_DISTRO set "KMODLAB_DISTRO=Ubuntu"
set "KMODLAB_CALLER=%CD%"
set "WSLENV=KMODLAB_CALLER/p:%WSLENV%"
wsl.exe -d %KMODLAB_DISTRO% --cd "%~dp0." --exec python3 -m kmodlab %*
exit /b %errorlevel%
