@echo off
rem One-click build on Windows: dist\PeripheralsDoctor\ (the app), plus
rem dist\PeripheralsDoctor-Setup-<version>.exe if Inno Setup 6 is installed (https://jrsoftware.org/isinfo.php),
rem otherwise dist\PeripheralsDoctor-<version>-windows.zip.
rem Needs Python 3.10+ from python.org (tick "Add python.exe to PATH") or the "py" launcher.
setlocal
cd /d "%~dp0"

where py >nul 2>nul && (set "PY=py -3") || (set "PY=python")
%PY% --version >nul 2>nul || (echo Python 3.10+ is required: https://www.python.org/downloads/ & goto :fail)

if not exist ".venv-build\Scripts\python.exe" (
  echo Creating build environment...
  %PY% -m venv .venv-build || goto :fail
)
set "VPY=.venv-build\Scripts\python.exe"
"%VPY%" -m pip install --upgrade pip >nul || goto :fail
echo Installing dependencies...
"%VPY%" -m pip install -e ".[dev]" || goto :fail
echo Running tests...
set QT_QPA_PLATFORM=offscreen
"%VPY%" -m pytest -q || goto :fail
set QT_QPA_PLATFORM=
echo Closing Peripherals Doctor if it is running (it may be hidden in the tray)...
if exist "dist\PeripheralsDoctor\PeripheralsDoctor.exe" start "" /wait "dist\PeripheralsDoctor\PeripheralsDoctor.exe" --quit
timeout /t 2 /nobreak >nul
echo Building the executable...
"%VPY%" scripts\build.py || goto :fail

"%VPY%" -c "import peripherals_doctor as p; open('dist/version.txt', 'w').write(p.__version__)" || goto :fail
set /p VER=<dist\version.txt
set "ISCC="
for %%i in (iscc.exe) do if not "%%~$PATH:i"=="" set "ISCC=%%~$PATH:i"
if not defined ISCC if exist "%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe" set "ISCC=%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe"
if not defined ISCC if exist "%LocalAppData%\Programs\Inno Setup 6\ISCC.exe" set "ISCC=%LocalAppData%\Programs\Inno Setup 6\ISCC.exe"
if defined ISCC (
  echo Building the installer...
  "%ISCC%" /Q /DAppVersion=%VER% installer\windows.iss || goto :fail
) else (
  echo Inno Setup not found - making a zip instead.
  powershell -NoProfile -Command "Compress-Archive -Force -Path 'dist\PeripheralsDoctor\*' -DestinationPath 'dist\PeripheralsDoctor-%VER%-windows.zip'" || goto :fail
)

echo.
echo Done. Run it now: %cd%\dist\PeripheralsDoctor\PeripheralsDoctor.exe
explorer "%cd%\dist"
exit /b 0

:fail
echo.
echo Build failed - see the messages above.
pause
exit /b 1
