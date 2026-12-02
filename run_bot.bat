@echo off
chcp 65001 >nul
title Bot Gmail Farm VMOS
cd /d "%~dp0"

if not exist ".env" (
    echo [ERROR] File .env belum ada! Jalankan install.bat terlebih dahulu.
    pause
    exit /b 1
)

python -u bot_test.py
echo.
pause
