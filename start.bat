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
rem Every device at home can open it, with the password this window shows. Only this PC: MEDVAULT_HOST=127.0.0.1 in config.env
if not defined MEDVAULT_HOST if not "%MEDVAULT_LOGIN%"=="1" set "MEDVAULT_HOST=0.0.0.0"
call .venv\Scripts\activate.bat
python run.py
pause
