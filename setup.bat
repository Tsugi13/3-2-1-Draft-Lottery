@echo off
REM Creates the virtualenv (.venv) and installs the dependencies.
cd /d "%~dp0"

if not exist .venv python -m venv .venv
call .venv\Scripts\activate.bat

python -m pip install --upgrade pip --quiet
pip install -r requirements.txt

echo.
echo Done. Run:  .venv\Scripts\activate ^&^& python app.py
