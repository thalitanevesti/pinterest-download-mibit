@echo off
chcp 65001 >nul
title Instalador - Mibit Pinterest Downloader
python --version >nul 2>&1
if errorlevel 1 (
  echo Python nao encontrado. Instale o Python 3.11+ e marque "Add Python to PATH".
  pause
  exit /b
)
python -m pip install --upgrade pip
python -m pip install yt-dlp playwright
python -m playwright install chromium
echo.
echo Instalacao concluida.
pause
