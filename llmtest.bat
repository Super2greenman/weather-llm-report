@echo off
chcp 936 >nul
title 大模型连通性自检
cd /d "%~dp0"

set "PY="
call :probe python
if not defined PY call :probe py
if not defined PY call :probe "%USERPROFILE%\.workbuddy\binaries\python\envs\default\Scripts\python.exe"
if not defined PY call :probe "D:/anaconda/python.exe"
if not defined PY call :probe "C:/Users/Lenovo/AppData/Local/Programs/Python/Python313/python.exe"
if not defined PY goto nodeps

%PY% cli.py llmtest
echo.
pause
exit /b 0

:probe
%~1 -c "import pandas, bs4, requests" >nul 2>&1
if errorlevel 1 goto :eof
set "PY=%~1"
goto :eof

:nodeps
echo [错误] 没找到装好依赖的 Python，请先 pip install -r requirements.txt
echo.
pause
exit /b 1
