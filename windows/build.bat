@echo off
rem Builds windows\dist\StaticFree.exe from this checkout.
rem Needs Python 3.12 or later. Set PYTHON to pick one, e.g.
rem   set PYTHON=C:\Python313\python.exe
rem The Microsoft Store Python is best avoided for PyInstaller builds.
rem Uses its own venv in windows\.venv.
setlocal
if "%PYTHON%"=="" set PYTHON=python
set ROOT=%~dp0..
set WIN=%~dp0
cd /d "%ROOT%" || exit /b 1

if not exist "%WIN%.venv\Scripts\python.exe" (
  "%PYTHON%" -m venv "%WIN%.venv" || exit /b 1
)
set PY=%WIN%.venv\Scripts\python.exe
"%PY%" -m pip install -q --upgrade pip || exit /b 1
"%PY%" -m pip install -q -e ".[dev,windows]" || exit /b 1

echo == tests
"%PY%" -m pytest -q || exit /b 1

echo == build
cd /d "%WIN%" || exit /b 1
"%PY%" -m PyInstaller --noconfirm --clean --distpath "%WIN%dist" --workpath "%WIN%build" staticfree.spec || exit /b 1

echo.
echo Built %WIN%dist\StaticFree.exe
