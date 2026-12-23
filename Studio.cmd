@echo off
setlocal
pushd "%~dp0"
if errorlevel 1 exit /b 1
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" -B -E -X utf8 -m sim.studio %*
) else (
    py -3.11 -B -E -X utf8 -m sim.studio %*
)
set "result=%errorlevel%"
popd
if not "%result%"=="0" pause
exit /b %result%
