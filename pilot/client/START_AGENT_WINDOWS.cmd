@echo off
REM Copyright (c) 2026 Nishant Singh
REM SPDX-License-Identifier: MIT
REM GreenSight IT - REAL PILOT agent on this PC: asks for the server address and WRITE key
REM Installs what is missing (uv, Python 3.12, packages) the first time. Works from any folder.
setlocal
set "GS_SETUP=%~dp0..\setup\Setup-And-Run.ps1"
if exist "%GS_SETUP%" goto found
set "GS_SETUP=%~dp0..\..\setup\Setup-And-Run.ps1"
if exist "%GS_SETUP%" goto found
set "GS_SETUP=%CD%\setup\Setup-And-Run.ps1"
if exist "%GS_SETUP%" goto found
echo Could not find setup\Setup-And-Run.ps1. Download or extract the whole project, then run this file from inside it.
pause
exit /b 1
:found
powershell -NoProfile -ExecutionPolicy Bypass -File "%GS_SETUP%" -Mode Agent %*
endlocal
