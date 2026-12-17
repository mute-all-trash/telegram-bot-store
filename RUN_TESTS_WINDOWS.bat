@echo off
setlocal
cd /d "%~dp0"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0RUN_TESTS_WINDOWS.ps1"
set "RESULT=%ERRORLEVEL%"
echo.
if not "%RESULT%"=="0" (
  echo Tests failed. See the log in test-logs.
) else (
  echo Tests passed. See the log in test-logs.
)
pause
exit /b %RESULT%
