@echo off
setlocal EnableExtensions DisableDelayedExpansion
pushd "%~dp0" || exit /b 1
title CAVAI 1.1.8 - Python 3.9

rem Dedicated CPython 3.9 x64 environment; OCP 7.7.2 supplies cp39 wheels.
set "CAVAI_PROBE=import sys,sysconfig; sys.exit(0 if sys.implementation.name == 'cpython' and sys.version_info[:2] == (3,9) and sysconfig.get_platform() == 'win-amd64' else 1)"
set "CAVAI_VENV=.venv-py39"
call :check_venv
if not errorlevel 1 goto dependencies
if exist "%CAVAI_VENV%" goto blocked_venv

echo [1/3] Locating a compatible Python interpreter...
set "CAVAI_BASE="
set "CAVAI_BASE_ARGS="
if defined CAVAI_PYTHON goto explicit_python
if defined CONDA_PREFIX call :probe_base "%CONDA_PREFIX%\python.exe"
for /f "delims=" %%P in ('where.exe python.exe 2^>nul') do if not defined CAVAI_BASE call :probe_base "%%P"
if defined CAVAI_BASE goto create
where.exe py.exe >nul 2>&1
if not errorlevel 1 (
    for %%V in (3.9) do if not defined CAVAI_BASE call :probe_launcher %%V
)
if defined CAVAI_BASE goto create
for %%V in (39) do (
    if not defined CAVAI_BASE call :probe_base "%LOCALAPPDATA%\Programs\Python\Python%%V\python.exe"
    if not defined CAVAI_BASE call :probe_base "%ProgramFiles%\Python%%V\python.exe"
)
if not defined CAVAI_BASE goto no_python
goto create

:explicit_python
call :probe_base "%CAVAI_PYTHON%"
if defined CAVAI_BASE goto create
echo ERROR: CAVAI_PYTHON must point to a compatible python.exe.
goto no_python

:create
"%CAVAI_BASE%" %CAVAI_BASE_ARGS% -I -c "import sys; print('Using Python', sys.version.split()[0], 'at', sys.executable)"
"%CAVAI_BASE%" %CAVAI_BASE_ARGS% -I -m venv "%CAVAI_VENV%"
if errorlevel 1 goto fail
call :check_venv
if errorlevel 1 goto fail

:dependencies
if not exist "%CAVAI_VENV%\cavai-1.1.8-py39.ready" goto install
call :check_imports >nul 2>&1
if not errorlevel 1 goto launch

:install
echo [2/3] Installing dependencies. First launch needs internet access.
"%CAVAI_VENV%\Scripts\python.exe" -m pip install --only-binary=cadquery-ocp -r requirements.txt
if errorlevel 1 goto fail
"%CAVAI_VENV%\Scripts\python.exe" -m pip install "pywin32>=306" "pycatia==0.10.1"
if errorlevel 1 echo Optional CATIA adapter unavailable. STEP mode is still available.
"%CAVAI_VENV%\Scripts\python.exe" -m pip check
if errorlevel 1 goto fail
call :check_imports
if errorlevel 1 goto fail
echo ok>"%CAVAI_VENV%\cavai-1.1.8-py39.ready"

:launch
echo [3/3] Starting CAVAI. Close with Ctrl+C.
"%CAVAI_VENV%\Scripts\python.exe" run.py --open-browser %*
if errorlevel 1 goto fail
popd
exit /b 0

:no_python
echo ERROR: This launcher requires x86-64 CPython 3.9 on Windows.
echo Install Python 3.9 x64 or run the following in Anaconda Prompt:
echo   conda create -n cavai39 python=3.9 -y
echo   conda activate cavai39
echo   cd /d "%CD%"
echo For a custom install, set CAVAI_PYTHON to the full path to python.exe.
goto fail

:blocked_venv
echo ERROR: %CAVAI_VENV% exists but cannot run a compatible Python.
echo Rename or remove .venv-py39 and run this script again. Existing .venv is not changed.
goto fail

:fail
echo CAVAI failed to start. See the error above.
popd
pause
exit /b 1

:check_venv
if not exist "%CAVAI_VENV%\Scripts\python.exe" exit /b 1
"%CAVAI_VENV%\Scripts\python.exe" -I -c "%CAVAI_PROBE%" >nul 2>&1
exit /b %errorlevel%

:probe_base
if not exist "%~1" exit /b 1
"%~1" -I -c "%CAVAI_PROBE%" >nul 2>&1
if errorlevel 1 exit /b 1
set "CAVAI_BASE=%~1"
exit /b 0

:probe_launcher
py -%~1 -I -c "%CAVAI_PROBE%" >nul 2>&1
if errorlevel 1 exit /b 1
set "CAVAI_BASE=py"
set "CAVAI_BASE_ARGS=-%~1"
exit /b 0

:check_imports
"%CAVAI_VENV%\Scripts\python.exe" -I -c "import OCP, agents, fastapi, dotenv, uvicorn, tiktoken, httpx, PIL; from agents.usage import Usage; Usage(); from importlib.metadata import version; assert version('cadquery-ocp') == '7.7.2'"
exit /b %errorlevel%
