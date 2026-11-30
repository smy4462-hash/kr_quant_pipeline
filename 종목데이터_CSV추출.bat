@echo off
chcp 65001 > nul
set PYTHONUTF8=1
title KR Quant Data Lake - CSV Exporter
cd /d "%~dp0"

set "PY_EXE="
if exist "%~dp0.venv\Scripts\python.exe" set "PY_EXE=%~dp0.venv\Scripts\python.exe"
if not defined PY_EXE if exist "%~dp0..\.venv\Scripts\python.exe" set "PY_EXE=%~dp0..\.venv\Scripts\python.exe"
if not defined PY_EXE if exist "%~dp0..\..\.venv\Scripts\python.exe" set "PY_EXE=%~dp0..\..\.venv\Scripts\python.exe"
if not defined PY_EXE set "PY_EXE=python"

"%PY_EXE%" tools\export_csv.py
echo.
pause