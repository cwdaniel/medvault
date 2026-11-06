@echo off
rem Builds the dashboard (web\) into web\out, which MedVault serves.
rem Run this after changing anything under web\. Needs Node.js 20+.
setlocal
cd /d "%~dp0web"
where npm >nul 2>&1 || (echo Node.js not found. Install it from https://nodejs.org & if not "%1"=="nopause" pause & exit /b 1)
if not exist node_modules (
  call npm ci || (echo npm install failed & if not "%1"=="nopause" pause & exit /b 1)
)
call npm run build || (echo Dashboard build failed & if not "%1"=="nopause" pause & exit /b 1)
echo Dashboard built. Restart MedVault (start.bat) to use it.
if not "%1"=="nopause" pause
