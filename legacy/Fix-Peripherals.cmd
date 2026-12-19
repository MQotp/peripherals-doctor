@echo off
rem Double-click to fix broken peripherals. Extra args are passed through,
rem e.g.  Fix-Peripherals.cmd -ForceClass Biometric
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0PeripheralDoctor.ps1" %*
