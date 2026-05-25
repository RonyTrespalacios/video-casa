@echo off
setlocal
cd /d "%~dp0musica"
echo Descargando musica de fondo (CC BY 4.0, Kevin MacLeod)...
curl -L -o "fondo.mp3" "https://incompetech.com/music/royalty-free/mp3-royaltyfree/Wallpaper.mp3" --retry 3 --max-time 120
if errorlevel 1 ( echo Fallo la descarga. & exit /b 1 )
echo OK: %CD%\fondo.mp3
exit /b 0
