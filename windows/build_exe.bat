@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

echo ==================================================
echo   LiveSub for Windows - 一键打包独立 EXE (PyInstaller)
echo ==================================================

if not exist ".venv\Scripts\python.exe" (
    call start_windows.bat
)

".venv\Scripts\python.exe" -m pip install pyinstaller
if errorlevel 1 (
    ".venv\Scripts\python.exe" -m pip install pyinstaller -i https://pypi.tuna.tsinghua.edu.cn/simple
)

echo 正在打包 dist\LiveSub\LiveSub.exe ...
".venv\Scripts\pyinstaller.exe" ^
    --noconfirm ^
    --clean ^
    --windowed ^
    --name "LiveSub" ^
    --hidden-import "pyaudiowpatch" ^
    --hidden-import "pyttsx3.drivers" ^
    --hidden-import "pyttsx3.drivers.sapi5" ^
    --hidden-import "websockets" ^
    --hidden-import "httpx" ^
    main.py

if errorlevel 1 (
    echo [错误] 打包失败。
    pause
    exit /b 1
)

echo.
echo [完成] 已生成独立程序目录：dist\LiveSub\LiveSub.exe
echo 双击即可在任意 Windows 10/11 电脑运行，无需安装 Python！
pause
