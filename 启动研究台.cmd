@echo off
cd /d "%~dp0"
powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "%~dp0tools\launch_desktop.ps1"
if errorlevel 1 (
  echo Launch failed. See docs\PORTABILITY.md and var\desktop\startup_error.log.
  pause
)
