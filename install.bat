@echo off
echo === TranslateX — Installing dependencies ===
echo.

python --version 2>nul
if %errorlevel% neq 0 (
    echo ERROR: Python not found. Please install Python 3.9+ from python.org
    pause
    exit /b 1
)

echo Installing Python packages...
pip install -r requirements.txt

if %errorlevel% neq 0 (
    echo.
    echo ERROR: Failed to install some packages.
    pause
    exit /b 1
)

echo.
echo === Installation complete! ===
echo OCR models: pip install -r requirements-export.txt ^&^& python scripts\export_onnx.py
echo Run:  python main.py
echo.
pause
