@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo === Altyazi Editoru kuruluyor ===

set "PY="
where py >nul 2>nul && set "PY=py"
if not defined PY if exist "%LOCALAPPDATA%\Programs\Python\Launcher\py.exe" set "PY=%LOCALAPPDATA%\Programs\Python\Launcher\py.exe"
if not defined PY (
  echo Python kuruluyor...
  winget install -e --id Python.Python.3.12 --scope user --accept-source-agreements --accept-package-agreements
  if exist "%LOCALAPPDATA%\Programs\Python\Launcher\py.exe" set "PY=%LOCALAPPDATA%\Programs\Python\Launcher\py.exe"
  if exist "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" if not defined PY set "PY=%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
)
if not defined PY (
  echo Python kurulamadi.
  pause & exit /b 1
)

if not exist .venv "%PY%" -m venv .venv
call .venv\Scripts\activate.bat
python -m pip install --upgrade pip
pip install PySide6 pyinstaller faster-whisper certifi || (pause & exit /b 1)

set "OUT=%LOCALAPPDATA%\AltyaziEditoru"
pyinstaller --noconfirm --windowed --name AltyaziEditoru --distpath "%OUT%\dist" --workpath "%OUT%\build" --specpath "%OUT%" --collect-all faster_whisper --collect-binaries ctranslate2 --hidden-import numpy altyazi.py || (pause & exit /b 1)

where ffmpeg >nul 2>nul
if errorlevel 1 (
  echo.
  echo FFmpeg kuruluyor...
  winget install -e --id Gyan.FFmpeg --accept-source-agreements --accept-package-agreements
)

powershell -NoProfile -Command "$s=(New-Object -ComObject WScript.Shell).CreateShortcut([Environment]::GetFolderPath('Desktop')+'\Altyazi Editoru.lnk');$s.TargetPath='%OUT%\dist\AltyaziEditoru\AltyaziEditoru.exe';$s.WorkingDirectory='%OUT%\dist\AltyaziEditoru';$s.Save()"

echo.
echo === BITTI ===
echo Masaustune "Altyazi Editoru" kisayolu eklendi.
pause
