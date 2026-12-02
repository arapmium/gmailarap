@echo off
title Install Dependencies - Bot Gmail Farm VMOS
cd /d "%~dp0"

echo ============================================================
echo        INSTALL DEPENDENCIES - BOT GMAIL FARM VMOS
echo ============================================================
echo.

where python >nul 2>&1
if errorlevel 1 (
    echo [ERROR] Python tidak ditemukan! Install Python 3.10+ terlebih dahulu.
    pause
    exit /b 1
)

echo [1/3] Mengecek versi Python...
python --version
echo.

echo [2/3] Menginstall library dari requirements.txt...
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
if errorlevel 1 (
    echo.
    echo [ERROR] Gagal menginstall requirements.txt!
    pause
    exit /b 1
)
echo.

echo [3/3] Mengecek ADB lokal ^(tools\adb\adb.exe^)...
if exist "tools\adb\adb.exe" (
    "tools\adb\adb.exe" version | findstr /i "Version"
    echo [OK] ADB lokal siap digunakan tanpa perlu setting PATH.
) else (
    where adb >nul 2>&1
    if errorlevel 1 (
        echo [PERINGATAN] ADB tidak ditemukan di tools\adb\ maupun PATH sistem.
    ) else (
        adb version | findstr /i "Version"
        echo [OK] ADB sistem siap digunakan.
    )
)
echo.

if not exist ".env" (
    echo [PERINGATAN] File .env belum ditemukan! Pastikan file .env sudah ada.
)

echo ============================================================
echo [SELESAI] Semua bahan siap. Jalankan run_bot.bat untuk mulai.
echo ============================================================
pause
