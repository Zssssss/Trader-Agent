@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

set PORT=8787
set MODEL=group/never-stuck

echo ============================================================
echo  Trader-Archives 本地部署
echo ============================================================

python --version >nul 2>&1
if errorlevel 1 (
    echo [X] 找不到 python，请先安装 Python 3.8+ 并加入 PATH
    pause & exit /b 1
)

netstat -ano | findstr /R /C:":%PORT% .*LISTENING" >nul
if not errorlevel 1 (
    echo [!] 端口 %PORT% 已被占用，可能已经在运行。
    echo     直接打开 http://127.0.0.1:%PORT%/  或先运行 stop.bat
    start "" "http://127.0.0.1:%PORT%/"
    pause & exit /b 0
)

echo [1/3] 启动服务（Magpie 网关 · %MODEL%）...
start "" /min cmd /c "timeout /t 2 >nul & start "" http://127.0.0.1:%PORT%/"

echo [2/3] 按 Ctrl+C 停止
echo [3/3] 局域网地址见下面输出（本机 + 192.168.x.x）
echo ------------------------------------------------------------
python server.py --port %PORT% --model %MODEL%
echo.
echo 服务已退出。
pause
