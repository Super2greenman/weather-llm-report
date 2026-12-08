@echo off
chcp 936 >nul
title 天气采集与大模型日报系统
cd /d "%~dp0"

echo ==========================================
echo    天气采集与大模型日报系统 - 启动器
echo ==========================================
echo.

set "PY="
call :probe python
if not defined PY call :probe py
if not defined PY call :probe "%USERPROFILE%\.workbuddy\binaries\python\envs\default\Scripts\python.exe"
if not defined PY call :probe "D:/anaconda/python.exe"
if not defined PY call :probe "%LOCALAPPDATA%\Programs\Python\Python313\python.exe"
if not defined PY goto nodeps

rem ---- 服务已经在跑就不用重复启动 ----
%PY% -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8000/api/health',timeout=2)" >nul 2>&1
if not errorlevel 1 goto already

echo [1/3] 解释器: %PY%
%PY% -c "import sys,flask;print('      Python',sys.version.split()[0],' Flask',flask.__version__)" 2>nul
if errorlevel 1 %PY% -c "import sys;print('      Python',sys.version.split()[0])"

echo [2/3] 初始化数据库...
%PY% cli.py init
if errorlevel 1 goto fail

echo [3/3] 启动服务: http://127.0.0.1:8000
echo.
echo       这个窗口不要关！关掉服务就停了。
echo       按 Ctrl+C 停止服务；日志在 logs\app.log
echo.
set OPEN_BROWSER=1
%PY% server.py
if errorlevel 3 goto oldflask
if errorlevel 2 goto portbusy
goto end

:probe
rem 依赖齐全，且 Flask 必须 >= 2.0（老版本不支持 @app.get 写法）
%~1 -c "import pandas, bs4, requests" >nul 2>&1
if errorlevel 1 goto :eof
%~1 -c "import sys;from importlib.metadata import version as v;maj=int(v('flask').split('.')[0]);sys.exit(0 if maj>=2 else 1)" >nul 2>&1
if errorlevel 1 goto :eof
set "PY=%~1"
goto :eof

:already
echo 服务已经在运行了，不需要重复启动。
echo 浏览器里打开: http://127.0.0.1:8000
echo.
echo 若该页面打不开，说明占用 8000 的是别的程序：
echo 复制 .env.example 为 .env，写 PORT=8010 后重新运行。
pause
exit /b 0

:oldflask
echo.
echo 该解释器的 Flask 版本过低，请看上面的提示处理。
pause
exit /b 3

:portbusy
echo.
echo 端口 8000 被占用，本次没有启动成功。
echo 请按上面的提示处理，或改用别的端口。
pause
exit /b 2

:nodeps
echo [错误] 没找到可用的 Python。
echo.
echo 需要 Python 3.9+ 且装有以下依赖（Flask 须 2.0 及以上）：
echo     python -m pip install -r requirements.txt
echo.
echo 若已装过但版本偏旧，升级一下：
echo     python -m pip install -U "flask>=2.2"
echo.
pause
exit /b 1

:fail
echo.
echo 启动失败，详情见 logs\app.log
pause
exit /b 1

:end
echo.
echo 服务已停止。
pause
