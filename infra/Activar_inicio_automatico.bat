@echo off
setlocal DisableDelayedExpansion
for %%I in ("%~dp0..\Iniciar_Bot_Demo.bat") do set "DEMO_BAT=%%~fI"
powershell -NoProfile -Command "$ErrorActionPreference='Stop'; $ws=New-Object -ComObject WScript.Shell; $f=Join-Path ([Environment]::GetFolderPath('Startup')) 'Bot Logistico Demo.lnk'; $s=$ws.CreateShortcut($f); $s.TargetPath=$env:DEMO_BAT; $s.WorkingDirectory=Split-Path -Parent $env:DEMO_BAT; $s.WindowStyle=7; $s.Save()"
if errorlevel 1 (
  echo Windows no pudo crear el acceso directo en Inicio.
  pause
  exit /b 1
)
echo El bot se abrira cuando inicies sesion en Windows con este usuario.
echo Para desactivarlo, quita el acceso directo Bot Logistico Demo de shell:startup.
pause
