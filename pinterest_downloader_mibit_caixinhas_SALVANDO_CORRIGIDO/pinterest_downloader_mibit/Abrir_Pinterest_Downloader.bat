@echo off
chcp 65001 >nul
cd /d "%~dp0"
python Pinterest_Downloader_Mibit.py
pause
