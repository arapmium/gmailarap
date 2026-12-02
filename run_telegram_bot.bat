@echo off
chcp 65001 >nul
title Telegram Controller - Bot Gmail Farm VMOS
cd /d "%~dp0"

if not exist ".env" (
    echo [ERROR] File .env belum ada!
    pause
    exit /b 1
)

python -u telegram_bot.py
echo.
pause
