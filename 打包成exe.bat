@echo off
chcp 936 >nul
setlocal
cd /d "%~dp0"

echo ============================================
echo   校园网快速登录 - 打包成 exe
echo ============================================
echo.

where python >nul 2>&1
if errorlevel 1 (
    echo [错误] 没找到 python 命令，请先安装 Python 3 并勾选 Add python.exe to PATH。
    pause
    exit /b 1
)

python -m PyInstaller --version >nul 2>&1
if errorlevel 1 (
    echo 第一次打包，正在安装 PyInstaller……
    python -m pip install pyinstaller
    if errorlevel 1 (
        echo [错误] PyInstaller 安装失败，请检查网络后重试。
        pause
        exit /b 1
    )
)

set "OUT=%USERPROFILE%\Desktop"
echo 开始打包，大约 10~30 秒。
echo 成品会放到：%OUT%\校园网登录.exe
echo.

python -m PyInstaller --noconfirm --clean --onefile --noconsole ^
  --name "校园网登录" ^
  --distpath "%OUT%" ^
  --workpath "%~dp0build" ^
  --specpath "%~dp0build" ^
  campus_login.pyw

if errorlevel 1 (
    echo.
    echo [失败] 打包出错，把上面的报错发给我看看。
    pause
    exit /b 1
)

if exist "%~dp0build" rmdir /s /q "%~dp0build"

echo.
echo [完成] 桌面上的「校园网登录.exe」就是成品，双击就能用。
echo.
echo 注意：exe 要放在普通文件夹里运行（桌面、D:\CampusLogin 都行），
echo       不要放回 D:\SB\0002 这种被沙箱标记过的目录，否则会提示
echo       无法创建临时文件。
echo.
pause