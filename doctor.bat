@echo off
chcp 65001 >nul
cd /d "%~dp0"
title 译声 · 字幕对不上时先跑这个体检
echo.
echo ============================================
echo   字幕跟视频对不上？先跑这个，它会告诉你原因
echo.
echo   现在请打开你要看的视频，让它正常播放、有声音
echo ============================================
echo.
".venv\Scripts\python.exe" doctor.py
echo.
echo 上面整段可以全选复制，发给我看。
pause
