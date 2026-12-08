@echo off
rem Starts MedVault (minimised) every time you log in to Windows. For start.bat only:
rem with Docker, Docker Desktop restarts MedVault by itself.
cd /d "%~dp0"
set "TARGET=%~dp0start.bat"
set "LNK=%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\MedVault.lnk"
powershell -NoProfile -Command ^
  "$s=(New-Object -ComObject WScript.Shell).CreateShortcut('%LNK%');" ^
  "$s.TargetPath='%TARGET%'; $s.WorkingDirectory='%~dp0'; $s.WindowStyle=7; $s.Save()"
if exist "%LNK%" (echo MedVault will start automatically when you log in.) else (echo Could not create the shortcut.)
echo To undo, delete: %LNK%
pause
