@echo off
setlocal DisableDelayedExpansion
pushd "%~dp0.." || exit /b 1
set "DEMO_RESULTADO=0"
call ".\Iniciar_Bot_Demo.bat" --pruebas
if errorlevel 1 set "DEMO_RESULTADO=1"
call ".\Iniciar_Bot_Demo.bat" --diagnostico
if errorlevel 1 set "DEMO_RESULTADO=1"
popd
pause
exit /b %DEMO_RESULTADO%
