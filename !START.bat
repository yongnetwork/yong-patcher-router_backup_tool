@echo off
SET PYTHONUNBUFFERED=TRUE
cd /d "%~dp0"
start cmd /k python\python.exe menu.py
