@echo off
chcp 65001 >nul
cd /d "%~dp0"
title Nota 网页版服务
python web_server.py
pause
