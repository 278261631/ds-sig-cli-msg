@echo off
setlocal
chcp 65001 >nul
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
set "ROOT=%~dp0"
if not exist "%ROOT%.venv\Scripts\python.exe" (
  echo Python environment not found. Run setup.ps1 first.
  exit /b 1
)
pushd "%ROOT%"
"%ROOT%.venv\Scripts\python.exe" -m signal_deepseek %*
set "CODE=%ERRORLEVEL%"
popd
exit /b %CODE%
