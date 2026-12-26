@echo off
setlocal
cd /d "%~dp0"
echo.
echo ==== MedVault setup ====
echo.

rem --- find Python 3.12 (3.11 also fine) ---
set "PY="
py -3.12 --version >nul 2>&1 && set "PY=py -3.12"
if not defined PY py -3.11 --version >nul 2>&1 && set "PY=py -3.11"
if not defined PY python --version >nul 2>&1 && set "PY=python"
if not defined PY (
  echo Python not found. Install Python 3.12 from https://www.python.org/downloads/
  echo and tick "Add python.exe to PATH" during install. Then run setup.bat again.
  pause & exit /b 1
)
echo Using: %PY%
%PY% --version

if not exist .venv (
  echo Creating virtual environment...
  %PY% -m venv .venv || (echo Failed to create venv & pause & exit /b 1)
)
call .venv\Scripts\activate.bat
python -m pip install --upgrade pip wheel

echo.
echo Installing PyTorch for the RTX 50-series (CUDA 12.8)...
pip install torch torchvision --index-url https://download.pytorch.org/whl/cu128 || (echo PyTorch install failed & pause & exit /b 1)

echo.
echo Installing MedVault requirements (includes TotalSegmentator)...
pip install -r requirements.txt || (echo Requirements install failed & pause & exit /b 1)

rem TotalSegmentator can pull in a CPU-only torch; force the CUDA build back.
python -c "import torch,sys; sys.exit(0 if torch.cuda.is_available() else 1)" || (
  echo Re-installing CUDA PyTorch...
  pip install --force-reinstall --no-deps torch torchvision --index-url https://download.pytorch.org/whl/cu128
)

echo.
echo Checking GPU...
python -c "import torch; print('CUDA available:', torch.cuda.is_available()); print('GPU:', torch.cuda.get_device_name(0) if torch.cuda.is_available() else 'none')"

if not exist config.env copy config.example.env config.env >nul

echo.
echo Building the dashboard (needs Node.js from https://nodejs.org)...
call build_ui.bat nopause || echo Dashboard build skipped - install Node.js, then run build_ui.bat.

echo.
echo Setup finished. Start MedVault with start.bat
pause
