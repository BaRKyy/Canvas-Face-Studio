@echo off
setlocal
set "PS=%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe"
if not exist "%PS%" set "PS=powershell.exe"
start "" "%PS%" -STA -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "%~dp0FaceStudio.ps1" %*
