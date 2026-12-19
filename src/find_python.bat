@echo off
rem Sets PY to a Python 3.12 or 3.11 command.
set "PY="
py -3.12 -c "pass" >nul 2>&1 && set "PY=py -3.12"
if not defined PY py -3.11 -c "pass" >nul 2>&1 && set "PY=py -3.11"
if not defined PY python -c "import sys; sys.exit(sys.version_info[:2] not in [(3, 12), (3, 11)])" >nul 2>&1 && set "PY=python"
if not defined PY exit /b 1
exit /b 0
