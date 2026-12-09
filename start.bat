@echo off
setlocal
:: ==============================================================================
::  start.bat - Windows launcher for the facts. offline assistant
::
::  Starts kiwix-serve (offline Wikipedia) and llama-server (the model) on free
::  ports, opens the chat page in your browser, and stops both when it exits.
::  No admin rights. Nothing is installed. Nothing is written outside this drive.
::
::  Usage:  start.bat              normal start
::          start.bat --probe      print the resolved paths and exit
:: ==============================================================================

title facts. - offline assistant
chcp 65001 >nul
set "HERE=%~dp0"
cd /d "%HERE%"

set "PY="
where py >nul 2>nul && set "PY=py -3"
if not defined PY (
    where python >nul 2>nul && set "PY=python"
)
if not defined PY (
    echo.
    echo   Python 3 was not found on this computer.
    echo   Install Python 3 from python.org ^(tick "Add python.exe to PATH"^), then run this file again.
    echo   Nothing was installed and nothing was changed by this launcher.
    echo.
    pause
    exit /b 3
)

%PY% "%HERE%server.py" %*
set "RC=%ERRORLEVEL%"

if not "%RC%"=="0" (
    echo.
    echo   The assistant stopped with code %RC%.
    echo   Check the messages above. Common causes:
    echo    - antivirus blocked bin\windows\kiwix-serve.exe or llama-server.exe
    echo    - the model file is missing from models\
    echo    - no .zim file in wiki\zim\
    echo.
    pause
)

endlocal & exit /b %RC%
