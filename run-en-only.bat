@echo off
setlocal
cd /d "%~dp0"
title Yisheng ASR Test
echo ============================================
echo   Yisheng - EN recognition test
echo   No translation in this mode.
echo.
echo   Start this file, then play an English video.
echo   If no text appears, run doctor.bat.
echo ============================================
echo.
if not exist "%~dp0.venv\Scripts\python.exe" (
  echo Missing runtime: .venv\Scripts\python.exe
  pause
  exit /b 1
)
"%~dp0.venv\Scripts\python.exe" "%~dp0main.py" --no-translate --console
echo.
echo Exited.
pause
