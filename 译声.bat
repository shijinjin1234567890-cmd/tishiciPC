@echo off
rem 译声 - 静默启动（无控制台黑窗口）
rem 真正干活的启动器是 译声.vbs（完全无窗口），本 bat 只是转调它。
rem 以后请直接双击 译声.vbs（或指向它的快捷方式），彻底不会有黑窗。
setlocal
if not exist "%~dp0译声.vbs" (
  echo Missing launcher: 译声.vbs
  pause
  exit /b 1
)
start "" wscript.exe "%~dp0译声.vbs"
exit
