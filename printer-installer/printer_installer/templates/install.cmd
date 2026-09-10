@echo off
setlocal
rem Printer One-Click Installer - bootstrap (ASCII only)
rem Usage: install.cmd [/action install|repair|rename|setip|remove|reinstall|status|menu] [/name "New name"] [/ip x.x.x.x] [/quiet] [/resume]
set "HERE=%~dp0"
if "%HERE:~-1%"=="\" set "HERE=%HERE:~0,-1%"

rem --- elevate if not admin (IExpress fallback path; the C# stub already elevates) ---
net session >nul 2>&1
if %errorlevel% neq 0 (
  echo Requesting administrator rights ...
  powershell -NoProfile -ExecutionPolicy Bypass -Command "Start-Process -FilePath '%ComSpec%' -ArgumentList '/c \"\"%~f0\" %*\"' -Verb RunAs -Wait"
  exit /b %errorlevel%
)

rem --- if driver payload is still zipped (IExpress layout), expand it ---
if exist "%HERE%\payload.zip" (
  echo Expanding payload ...
  powershell -NoProfile -ExecutionPolicy Bypass -Command "Add-Type -AssemblyName System.IO.Compression.FileSystem; [System.IO.Compression.ZipFile]::ExtractToDirectory('%HERE%\payload.zip', '%HERE%')"
)

if not exist "%HERE%\install.ps1" (
  echo install.ps1 not found.
  exit /b 2
)

powershell -NoProfile -ExecutionPolicy Bypass -File "%HERE%\install.ps1" -PackageRoot "%HERE%" %*
set RC=%errorlevel%
exit /b %RC%
