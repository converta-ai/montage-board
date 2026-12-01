@echo off
rem Montage Board: start the service and open the browser.
rem If the service is already running, this only opens the browser.
cd /d "%~dp0.."
"%~dp0..\.python\cpython-3.12-windows-x86_64-none\python.exe" -X utf8 run.py --open
if errorlevel 1 pause
