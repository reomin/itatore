@echo off
cd /d "%~dp0"
py -m pip install --upgrade yfinance
py server.py
pause
