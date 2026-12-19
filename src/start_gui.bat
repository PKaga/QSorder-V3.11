@echo off
cd /d "%~dp0"
if exist .venv\Scripts\python.exe goto :install
call find_python.bat || goto :error
%PY% -m venv .venv || goto :error
:install
.venv\Scripts\python.exe -m pip install -q -r requirements.txt || goto :error
start "" .venv\Scripts\pythonw.exe qsorder_gui.py
exit /b 0
:error
echo Start failed. Is Python 3.12 or 3.11 installed?
pause
exit /b 1
