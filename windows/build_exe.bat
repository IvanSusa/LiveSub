@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

set "APP_VERSION=1.2.1"

echo ============================================================
echo   LiveSub for Windows v%APP_VERSION% - 一键打包 EXE 安装程序
echo ============================================================

if not exist ".venv\Scripts\python.exe" (
    echo [1/4] 未检测到 .venv，正在初始化虚拟环境与依赖...
    where python >nul 2>&1
    if errorlevel 1 (
        echo [错误] 未检测到 Python，请先安装 Python 3.10~3.12（勾选 Add Python to PATH）。
        pause
        exit /b 1
    )
    python -m venv .venv
    if errorlevel 1 (
        echo [错误] 创建虚拟环境失败。
        pause
        exit /b 1
    )
)

echo [2/4] 安装运行依赖与 PyInstaller ...
".venv\Scripts\python.exe" -m pip install -r requirements.txt pyinstaller
if errorlevel 1 (
    ".venv\Scripts\python.exe" -m pip install -r requirements.txt pyinstaller -i https://pypi.tuna.tsinghua.edu.cn/simple
    if errorlevel 1 (
        echo [错误] 依赖安装失败，请检查网络连接。
        pause
        exit /b 1
    )
)

echo [3/4] 使用 PyInstaller 构建 dist\LiveSub\LiveSub.exe ...
".venv\Scripts\pyinstaller.exe" --noconfirm --clean LiveSub.spec
if errorlevel 1 (
    echo [错误] PyInstaller 打包失败。
    pause
    exit /b 1
)

echo [4/4] 检查 Inno Setup 以生成单文件安装程序 LiveSub-Setup-%APP_VERSION%-x64.exe ...
set "ISCC_BIN="
if exist "%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe" set "ISCC_BIN=%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe"
if exist "%ProgramFiles%\Inno Setup 6\ISCC.exe" set "ISCC_BIN=%ProgramFiles%\Inno Setup 6\ISCC.exe"
where iscc >nul 2>&1 && for /f "delims=" %%i in ('where iscc') do set "ISCC_BIN=%%i"

if defined ISCC_BIN (
    echo 正在使用 Inno Setup 编译安装程序...
    "%ISCC_BIN%" /DAppVersion=%APP_VERSION% "installer\LiveSubSetup.iss"
    if errorlevel 1 (
        echo [警告] Inno Setup 编译失败，但便携目录 dist\LiveSub\LiveSub.exe 已成功生成。
    ) else (
        echo.
        echo [完成] 已生成单文件 Windows 安装包：
        echo   dist\LiveSub-Setup-%APP_VERSION%-x64.exe
        echo 同时保留免安装目录：dist\LiveSub\LiveSub.exe
    )
) else (
    echo [提示] 未检测到 Inno Setup 6，正在额外构建单文件便携版 dist\LiveSub-Portable-%APP_VERSION%-x64.exe ...
    ".venv\Scripts\pyinstaller.exe" ^
        --noconfirm ^
        --onefile ^
        --windowed ^
        --name "LiveSub-Portable-%APP_VERSION%-x64" ^
        --hidden-import "pyaudiowpatch" ^
        --hidden-import "pyttsx3.drivers" ^
        --hidden-import "pyttsx3.drivers.sapi5" ^
        --hidden-import "websockets" ^
        --hidden-import "httpx" ^
        --collect-submodules "livesub" ^
        main.py
    echo.
    echo [完成] 已生成单文件便携 EXE：dist\LiveSub-Portable-%APP_VERSION%-x64.exe
    echo 如需生成带安装向导与卸载程序的 Setup.exe，可安装 Inno Setup 6 或通过 GitHub Actions 自动构建。
)

pause
