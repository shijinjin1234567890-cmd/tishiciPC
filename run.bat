@echo off
setlocal
cd /d "%~dp0"
title Yisheng Live Subtitles
echo ============================================
echo   Yisheng - live EN/ZH subtitles
echo   Loading models, about 10 seconds...
echo.
echo   If no subtitles, run doctor.bat
echo   Alt+M menu / Alt+H hide / Alt+Q quit
echo.
echo   [DEBUG MODE] DEBUG_AUDIO=1 (timing logs on)
echo ============================================
echo.
if not exist "%~dp0.venv\Scripts\python.exe" (
  echo Missing runtime: .venv\Scripts\python.exe
  pause
  exit /b 1
)
set DEBUG_AUDIO=1
"%~dp0.venv\Scripts\python.exe" "%~dp0main.py"
echo.
echo Exited.
pause
