@echo off
chcp 65001 > nul
cd /d "%~dp0"

set "PY_EXE="
if exist ".venv\Scripts\python.exe" set "PY_EXE=.venv\Scripts\python.exe"
if not defined PY_EXE if exist "..\.venv\Scripts\python.exe" set "PY_EXE=..\.venv\Scripts\python.exe"
if not defined PY_EXE if exist "..\..\.venv\Scripts\python.exe" set "PY_EXE=..\..\.venv\Scripts\python.exe"
if not defined PY_EXE set "PY_EXE=python"

"%PY_EXE%" tools/update_data.py
pause