@echo off
cd /d "%~dp0"
title MedVault
if not exist .venv (
  echo Run setup.bat first.
  pause & exit /b 1
)
if exist config.env (
  for /f "usebackq eol=# tokens=1,* delims==" %%a in ("config.env") do (
    if not "%%a"=="" set "%%a=%%b"
  )
)
call .venv\Scripts\activate.bat
python run.py
pause
