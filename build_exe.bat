@echo off
setlocal
cd /d "%~dp0"

python -m pip install --upgrade pip
python -m pip install -r requirements.txt pyinstaller

python -m PyInstaller ^
  --noconfirm ^
  --onefile ^
  --windowed ^
  --name "SpotifyUpgrader" ^
  --paths "scripts" ^
  --add-data "ui\Spotify-UI.html;ui" ^
  "scripts\desktop_app.py"

echo.
echo Build finished: dist\SpotifyUpgrader.exe
pause
