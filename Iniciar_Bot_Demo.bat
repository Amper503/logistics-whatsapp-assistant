@echo off
setlocal DisableDelayedExpansion
cd /d "%~dp0" || exit /b 1
title Bot Logistico Demo - Python
set "PYTHONUTF8=1"
set "PYTHONDONTWRITEBYTECODE=1"
if not exist "src\bot.py" goto carpeta
if not exist "infra\docker-compose.yml" goto carpeta
if not exist "infra\arranque.py" goto carpeta
findstr /L /C:"def tarea_horaria(" "src\bot.py" >nul
if errorlevel 1 goto carpeta
set "DEMO_PY=python"
set "DEMO_ARG="
if exist "venv\Scripts\python.exe" set "DEMO_PY=venv\Scripts\python.exe"
if exist ".venv\Scripts\python.exe" set "DEMO_PY=.venv\Scripts\python.exe"
"%DEMO_PY%" -c "import sys; sys.exit(sys.version_info < (3,10))" >nul 2>&1
if not errorlevel 1 goto dependencias
set "DEMO_PY=py"
set "DEMO_ARG=-3"
py -3 -c "import sys; sys.exit(sys.version_info < (3,10))" >nul 2>&1
if not errorlevel 1 goto dependencias
echo Windows no encuentra Python 3.10 o posterior. Revisa la instalacion que usaba el bot.
goto fallo
:dependencias
"%DEMO_PY%" %DEMO_ARG% -c "import flask,waitress,requests,schedule,dotenv; from zoneinfo import ZoneInfo; ZoneInfo('America/Lima')" >nul 2>&1
if not errorlevel 1 goto iniciar
echo Instalando las dependencias de requirements.txt...
"%DEMO_PY%" %DEMO_ARG% -m pip install --disable-pip-version-check -r requirements.txt
if errorlevel 1 goto fallo
:iniciar
if /I "%~1"=="--pruebas" goto pruebas
if /I "%~1"=="--diagnostico" goto diagnostico
if /I "%~1"=="--accesos" goto accesos
if /I "%~1"=="--vincular" goto vincular
if not exist ".env" goto sinconfig
"%DEMO_PY%" %DEMO_ARG% -X utf8 -u infra\arranque.py
if errorlevel 1 goto fallo
exit /b 0
:pruebas
title Bot Logistico Demo - Pruebas de codigo
"%DEMO_PY%" %DEMO_ARG% -X utf8 -m unittest discover -s pruebas -v
exit /b %errorlevel%
:diagnostico
title Bot Logistico Demo - Diagnostico
"%DEMO_PY%" %DEMO_ARG% -X utf8 -u infra\diagnostico.py
exit /b %errorlevel%
:accesos
title Bot Logistico Demo - Administrar accesos
"%DEMO_PY%" %DEMO_ARG% -X utf8 -u infra\administracion.py accesos
exit /b %errorlevel%
:vincular
title Bot Logistico Demo - Vincular WhatsApp
"%DEMO_PY%" %DEMO_ARG% -X utf8 -u infra\administracion.py vincular
exit /b %errorlevel%
:sinconfig
echo Falta .env en la carpeta del bot. Sigue Primera instalacion en README.md.
echo Si este equipo ya usa el bot, copia tu .env de trabajo a esta carpeta.
goto fallo
:carpeta
echo Extrae la carpeta completa del ZIP antes de iniciar el bot.
echo Debe incluir requirements.txt y las carpetas src e infra.
:fallo
pause
exit /b 1
