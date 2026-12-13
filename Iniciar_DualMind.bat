@echo off
title DualMind
cd /d "%~dp0"
if exist ".venv\Scripts\pythonw.exe" (
    start "" ".venv\Scripts\pythonw.exe" main.py
) else (
    "%USERPROFILE%\.local\bin\uv.exe" run python main.py
)
