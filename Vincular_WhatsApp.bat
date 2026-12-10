@echo off
setlocal DisableDelayedExpansion
pushd "%~dp0" || exit /b 1
call ".\Iniciar_Bot_Demo.bat" --vincular
set "DEMO_RESULTADO=%errorlevel%"
popd
pause
exit /b %DEMO_RESULTADO%
