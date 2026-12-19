@echo off
setlocal
cd /d "%~dp0"

echo [1/3] Preparing the build environment ...
call find_python.bat || goto :nopython
echo Using: %PY%
if not exist .venv-build\Scripts\python.exe (
    %PY% -m venv .venv-build || goto :error
)
.venv-build\Scripts\python.exe -m pip install -q --upgrade pip || goto :error
.venv-build\Scripts\python.exe -m pip install -q -r requirements-build.txt || goto :error

if not exist lame.exe echo WARNING: lame.exe is missing in this folder. Without it, WAV files are saved.

echo [2/3] Building QSOrder.exe ...
.venv-build\Scripts\python.exe -m PyInstaller --noconfirm --clean qsorder.spec || goto :error

echo [3/3] Quick test: listing audio input devices ...
dist\QSOrder.exe --recorder -q || goto :error

echo.
echo Done. Program: %~dp0dist\QSOrder.exe
pause
exit /b 0

:nopython
echo Python 3.12 or 3.11 was not found. See BUILD_EXE.md, step 1.
pause
exit /b 1

:error
echo.
echo ERROR: The build was aborted. The message is shown above.
pause
exit /b 1
