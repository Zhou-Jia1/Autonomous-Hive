@echo off
setlocal
pushd "%~dp0" || exit /b 1
where py >nul 2>nul
if errorlevel 1 (
    python scripts\start.py %*
) else (
    py -3 scripts\start.py %*
)
set "hive_result=%errorlevel%"
popd
if not "%hive_result%"=="0" pause
exit /b %hive_result%
