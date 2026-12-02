@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo ============================================
echo  串口上报与手机网页监测 · 上位机（真实串口）
echo  使用前：关闭串口助手，确认下面的 COM 号
echo ============================================
set /p COM=请输入串口号（例如 COM3）:
set /p BAUD=波特率（回车默认 115200）:
if "%BAUD%"=="" set BAUD=115200
py server.py --serial %COM% --baud %BAUD% --port 8765
pause
