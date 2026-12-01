@echo off
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0well_agent_web\start-web.ps1"
if errorlevel 1 pause
