@echo off
setlocal
cd /d "%~dp0"
if not exist .venv (
    python -m venv .venv
)
.venv\Scripts\pip install -q -r requirements.txt
.venv\Scripts\pyinstaller --clean --noconfirm exidash_pos.spec
echo Built single-file portable Windows EXE: %cd%\dist\ExiDash-Store-POS-Portable.exe
pause
