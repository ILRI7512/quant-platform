@echo off
setlocal
cd /d "%~dp0web" || exit /b 1
call npm.cmd run research
if errorlevel 1 (
  echo Could not build the offline workbench. See docs\XAUUSDm_RESEARCH.md
  pause
  exit /b 1
)
start "" "%cd%\dist\XAUUSDm.html"
