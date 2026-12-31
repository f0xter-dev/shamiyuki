@echo off
rem ============================================================
rem  ShamiYuki - Windows build.
rem  Compiles the Python code to machine code with Nuitka, so the
rem  testers get a program without the source code.
rem  Needs: Windows 10/11 and Python 3.12 from python.org.
rem  Result: dist\ShamiYuki-windows.zip  (send this to testers)
rem ============================================================
setlocal
cd /d "%~dp0"

py -3.12 --version >nul 2>&1
if errorlevel 1 (
  echo Python 3.12 not found. Install it from https://www.python.org/downloads/windows/
  echo ^(Windows installer 64-bit, tick "Add python.exe to PATH"^), then run this file again.
  pause & exit /b 1
)

if not exist .venv-win (
  echo [1/4] Creating environment...
  py -3.12 -m venv .venv-win || goto :fail
)
echo [2/4] Installing libraries...
.venv-win\Scripts\python -m pip install -q --upgrade pip || goto :fail
.venv-win\Scripts\python -m pip install -q -r requirements-windows.txt nuitka==4.4.4 ordered-set zstandard || goto :fail

rem Version comes from shamiyuki/__init__.py, so the exe and the update check always agree.
for /f "delims=" %%v in ('.venv-win\Scripts\python -c "import shamiyuki; print(shamiyuki.__version__)"') do set VER=%%v
echo Version %VER%
echo [3/4] Compiling (first time takes 10-20 minutes; Nuitka may download a C compiler)...
if exist build-win rmdir /s /q build-win
.venv-win\Scripts\python -m nuitka main.py ^
  --standalone ^
  --windows-icon-from-ico=assets/icon.ico ^
  --assume-yes-for-downloads ^
  --windows-console-mode=disable ^
  --output-dir=build-win ^
  --output-filename=ShamiYuki.exe ^
  --product-name="ShamiYuki" --file-description="ShamiYuki" ^
  --company-name="ShamiYuki" --file-version=%VER% --product-version=%VER% ^
  --include-data-dir=shamiyuki/ui=shamiyuki/ui ^
  --include-data-dir=shamiyuki/default_samples=shamiyuki/default_samples ^
  --include-module=webview.platforms.winforms ^
  --include-module=webview.platforms.edgechromium ^
  --include-package-data=webview ^
  --include-package=clr_loader --include-package-data=clr_loader ^
  --include-package=pythonnet --include-package-data=pythonnet ^
  --include-module=pyaudiowpatch ^
  --nofollow-import-to=PyQt5,PyQt6,PySide2,PySide6,qtpy,gi,cefpython3 ^
  || goto :fail

echo [4/4] Packing...
if exist build-win\ShamiYuki rmdir /s /q build-win\ShamiYuki
move build-win\main.dist build-win\ShamiYuki >nul || goto :fail
if not exist dist mkdir dist
if exist dist\ShamiYuki-windows.zip del dist\ShamiYuki-windows.zip
powershell -NoProfile -Command "Compress-Archive -Path 'build-win\ShamiYuki' -DestinationPath 'dist\ShamiYuki-windows.zip'" || goto :fail

echo.
echo Done: dist\ShamiYuki-windows.zip  (version %VER%)
echo Upload it to the GitHub release v%VER% - see README, "Releasing an update".
echo Test it first: build-win\ShamiYuki\ShamiYuki.exe
pause
exit /b 0

:fail
echo.
echo BUILD FAILED - copy the text above and send it.
pause
exit /b 1
