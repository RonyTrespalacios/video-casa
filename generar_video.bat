@echo off
setlocal EnableExtensions
cd /d "%~dp0"

REM Evita que la ventana se cierre al instante al hacer doble clic (salvo variable abajo)
if not defined NO_PAUSE_AT_END set "DO_PAUSE=1"

REM === Ajusta aqui si quieres ===
set "SALIDA=casa_tour.mp4"
if not defined MUSICA set "MUSICA=musica\fondo.mp3"

set "VENV_DIR=.venv"
set "VENV_PY=%VENV_DIR%\Scripts\python.exe"
set "REQ_FILE=requirements.txt"

REM --- Python del sistema (para crear el venv) ---
set "PY_SYS=python"
set "PY_SYSARGS="
where python >nul 2>&1
if errorlevel 1 (
  where py >nul 2>&1
  if errorlevel 1 (
    echo.
    echo [ERROR] No se encontro ni "python" ni "py" en el PATH.
    echo Instala Python 3.10+ desde https://www.python.org/downloads/
    goto :fin_error
  )
  set "PY_SYS=py"
  set "PY_SYSARGS=-3"
)

REM Comprobar version minima antes de crear el venv
%PY_SYS% %PY_SYSARGS% -c "import sys; raise SystemExit(0 if sys.version_info>=(3,10) else 1)" 2>nul
if errorlevel 1 (
  echo.
  echo [ERROR] Se requiere Python 3.10 o superior.
  %PY_SYS% %PY_SYSARGS% --version 2>nul
  goto :fin_error
)

REM --- Crear entorno virtual si no existe ---
if not exist "%VENV_PY%" (
  echo.
  echo Creando entorno virtual en %VENV_DIR% ...
  %PY_SYS% %PY_SYSARGS% -m venv "%VENV_DIR%"
  if errorlevel 1 (
    echo [ERROR] No se pudo crear el entorno virtual.
    goto :fin_error
  )
)

call "%VENV_DIR%\Scripts\activate.bat"
set "PY=%VENV_PY%"
set "PYARGS="

REM --- Verificar e instalar dependencias ---
if not exist "%REQ_FILE%" (
  echo.
  echo [ERROR] No se encontro %REQ_FILE%
  goto :fin_error
)

"%VENV_PY%" -c "import edge_tts" 2>nul
if errorlevel 1 (
  echo.
  echo Instalando dependencias desde %REQ_FILE% ...
  "%VENV_PY%" -m pip install --upgrade pip
  if errorlevel 1 goto :fin_error
  "%VENV_PY%" -m pip install -r "%REQ_FILE%"
  if errorlevel 1 (
    echo [ERROR] Fallo la instalacion de dependencias.
    goto :fin_error
  )
  "%VENV_PY%" -c "import edge_tts" 2>nul
  if errorlevel 1 (
    echo [ERROR] edge-tts no quedo instalado correctamente.
    goto :fin_error
  )
  echo Dependencias instaladas.
) else (
  echo Entorno virtual listo ^(dependencias OK^).
)

where ffmpeg >nul 2>&1
if errorlevel 1 (
  echo.
  echo [ERROR] No se encontro ffmpeg en el PATH.
  echo Instala FFmpeg, abre una terminal NUEVA y vuelve a ejecutar este .bat.
  goto :fin_error
)

echo Generando video con narracion (guion.md^)...
echo Carpeta: %CD%
echo Python: %VENV_PY%
echo.

set PYTHONUNBUFFERED=1
set PYTHONIOENCODING=utf-8

if exist "%MUSICA%" (
  echo Incluyendo musica: %MUSICA%
  %PY% %PYARGS% scripts\build_tour_video.py --assets assets --guion guion.md --output "%SALIDA%" --reuse-tts-cache --music "%MUSICA%" --verbose --ffmpeg-progress
) else (
  echo Aviso: no existe "%MUSICA%" — solo voz. Coloca fondo.mp3 en musica\ o define MUSICA.
  %PY% %PYARGS% scripts\build_tour_video.py --assets assets --guion guion.md --output "%SALIDA%" --reuse-tts-cache --verbose --ffmpeg-progress
)

if errorlevel 1 (
  echo.
  echo [ERROR] Fallo en la generacion. Revisa los mensajes de arriba.
  goto :fin_error
)

echo.
echo Listo: %CD%\%SALIDA%
goto :fin_ok

:fin_error
if defined DO_PAUSE (
  echo.
  pause
)
exit /b 1

:fin_ok
if defined DO_PAUSE (
  echo.
  pause
)
exit /b 0
