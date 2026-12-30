@echo off
SET PYTHONUNBUFFERED=TRUE
SET PATCHER_LANG=en
cd /d "%~dp0"

if "%~1"=="" goto menu

python\python.exe %*
goto :EOF

:menu
python\python.exe menu.py
goto :EOF
