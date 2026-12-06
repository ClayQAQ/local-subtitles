@echo off
setlocal
set "PSModulePath="
"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -ExecutionPolicy Bypass -File "%~dp0Install.ps1" %*
set "setupResult=%ERRORLEVEL%"
if not "%setupResult%"=="0" pause
exit /b %setupResult%
