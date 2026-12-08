@echo off
chcp 65001 >nul
title TubeFlow Baslatiliyor...

set "PYTHON_EXE=%LOCALAPPDATA%\Programs\Python\Python312\pythonw.exe"
if not exist "%PYTHON_EXE%" (
    set "PYTHON_EXE=pythonw"
)

start "" "%PYTHON_EXE%" "%~dp0app.py"
exit
