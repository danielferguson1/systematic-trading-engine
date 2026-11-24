@echo off
rem Starts the dashboard (dashboard.py) on http://localhost:8501 and opens it in the default browser.
rem If it is already running, only the browser opens: double-clicking never starts a second server.
rem launch_dashboard_silent.vbs runs this file with no console window; the Desktop shortcut runs that.
cd /d "%~dp0"
if exist ".venv\Scripts\activate.bat" call ".venv\Scripts\activate.bat"
call :listening && goto open
python -c "import streamlit, plotly" 2>nul || goto missing
start "" /b python -m streamlit run dashboard.py --server.headless true --server.port 8501
rem wait up to 60 s for the server before opening the browser
for /l %%i in (1,1,60) do (
    call :listening && goto open
    ping -n 2 127.0.0.1 >nul
)
:open
start "" http://localhost:8501
exit /b 0

:listening
netstat -an | findstr /r /c:":8501 .*LISTENING" >nul
exit /b

:missing
rem no console window to print to: say it in a message box
powershell -NoProfile -Command "Add-Type -AssemblyName PresentationFramework; [void][System.Windows.MessageBox]::Show('Python or the dashboard packages were not found. Install Python 3, then run this once in the bot folder:  pip install -r requirements.txt', 'Qwen Trading Bot')"
exit /b 1
