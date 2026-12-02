@echo off
chcp 65001 >nul
setlocal
set PORT=8787

echo 正在停止 %PORT% 端口上的 Trader-Archives 服务...
netstat -ano | findstr /R /C:":%PORT% .*LISTENING" >nul
if errorlevel 1 (
    echo   没有发现监听 %PORT% 的进程。
) else (
    for /f "tokens=5" %%p in ('netstat -ano ^| findstr /R /C:":%PORT% .*LISTENING"') do (
        echo   结束进程 PID %%p
        taskkill /PID %%p /F >nul 2>&1
    )
)
echo 完成。
timeout /t 2 >nul
