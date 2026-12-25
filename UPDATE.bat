@echo off
REM ============================================================
REM  NERVA - UPDATE  (Windows 11, double-click)
REM  Repairs what an update that was cut off left damaged, then
REM  updates to the newest version. Close Nerva first.
REM    UPDATE.bat           repair, then update
REM    UPDATE.bat repair    repair only
REM    UPDATE.bat check     only say what is damaged
REM    UPDATE.bat stash     update, and set your own changes to
REM                         the code aside in git first
REM    UPDATE.bat test      update, then run the whole test suite
REM  Your data is backed up first and is not touched otherwise.
REM  No terminal knowledge needed - just double-click this file.
REM ============================================================
setlocal enableextensions enabledelayedexpansion
cd /d "%~dp0"
title NERVA - Update

echo.
echo ============================================================
echo   NERVA - UPDATE
echo ============================================================
echo.

set "HOW=--update"
if /I "%~1"=="repair" set "HOW=--files"
if /I "%~1"=="check"  set "HOW=--check"
if /I "%~1"=="stash"  set "HOW=--update --stash"

REM --- Find Python: the one of this install, else the computer's ---
set "PY=.venv\Scripts\python.exe"
"%PY%" -c "pass" >nul 2>&1
if errorlevel 1 (
  set "PY=py"
  !PY! -c "pass" >nul 2>&1
  if errorlevel 1 set "PY=python"
)
"%PY%" -c "pass" >nul 2>&1
if errorlevel 1 (
  echo [ERROR] Python is not installed or not in PATH.
  echo Download it from https://www.python.org/downloads/ and check
  echo "Add Python to PATH" during installation.
  pause
  exit /b 1
)

REM --- The repair program itself may be the file that was cut off ---
REM (an empty one ends without an error, so its answer is what counts)
"%PY%" scripts\update_repair.py --help 2>nul | findstr /C:"--files" >nul
if errorlevel 1 (
  git checkout HEAD -- scripts/update_repair.py scripts/bootstrap.py
  if errorlevel 1 (
    echo   [ERROR] scripts\update_repair.py is damaged and git could not put it back.
    echo   The line above says why.
    pause
    exit /b 1
  )
)

REM cmd reads this file while it runs, and the update may replace it: everything
REM from here on is one block, which cmd has read as a whole before it starts.
(
  "%PY%" scripts\update_repair.py !HOW!
  set "RC=!errorlevel!"
  echo.
  if "!RC!"=="0" (
    echo   [OK] Done. Start the app with START.bat
  ) else (
    echo   [WARNING] Not finished: the lines above say which part is damaged and what to do.
    echo   Your data and your own changes are where they were. You can run UPDATE.bat again.
  )
  if "!RC!"=="0" if /I "%~1"=="test" (
    ".venv\Scripts\python.exe" -m pytest -q
    if errorlevel 1 (echo   [WARNING] Some tests failed ^(see above^).) else (echo   [OK] Everything passed.)
  )
  echo.
  echo Press any key to close...
  pause >nul
  exit /b !RC!
)
