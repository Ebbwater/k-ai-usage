@echo off
setlocal EnableExtensions
rem KAIUSAGE launcher for Windows (cmd.exe). Mirrors the POSIX `kaiusage`
rem launcher: resolve %~f0, load the profile into the environment, then exec
rem bin\kaiusage.exe from the install root.
set "SOURCE=%~f0"
:resolve
if not exist "%SOURCE%" goto resolved
for %%I in ("%SOURCE%") do set "SCRIPT_ROOT=%%~dpI"
goto resolved
:resolved
if "%SCRIPT_ROOT:~-1%"=="\" set "SCRIPT_ROOT=%SCRIPT_ROOT:~0,-1%"

if not defined KAIUSAGE_CONFIG (
  if defined XDG_CONFIG_HOME (
    set "KAIUSAGE_CONFIG=%XDG_CONFIG_HOME%\kaiusage\kaiusage.env"
  ) else if defined APPDATA (
    set "KAIUSAGE_CONFIG=%APPDATA%\kaiusage\kaiusage.env"
  )
)
if defined KAIUSAGE_CONFIG if exist "%KAIUSAGE_CONFIG%" (
  for /f "usebackq tokens=1,* delims==" %%A in ("%KAIUSAGE_CONFIG%") do (
    if not "%%A"=="" if not "%%A:~0,1%"=="#" (
      set "%%A=%%B"
    )
  )
)

if not defined KAIUSAGE_HOME set "KAIUSAGE_HOME=%SCRIPT_ROOT%"
if not defined KAIUSAGE_HELPER set "KAIUSAGE_HELPER=%KAIUSAGE_HOME%\scripts\live_snapshot.py"

if not exist "%KAIUSAGE_HOME%\bin\kaiusage.exe" (
  echo kaiusage: binary not found: %KAIUSAGE_HOME%\bin\kaiusage.exe 1>&2
  echo Run install.ps1 ^(or make build^) from %KAIUSAGE_HOME% 1>&2
  exit /b 127
)

pushd "%KAIUSAGE_HOME%"
"%KAIUSAGE_HOME%\bin\kaiusage.exe" %*
set "KAI_RC=%ERRORLEVEL%"
popd
exit /b %KAI_RC%
