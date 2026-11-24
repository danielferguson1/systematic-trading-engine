@echo off
rem Puts a "Qwen Trading Bot" shortcut on your Desktop. It opens the dashboard with no console window
rem (wscript.exe runs launch_dashboard_silent.vbs, which runs launch_dashboard.bat hidden).
rem Run it again after moving this folder.
set "REPO=%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$repo = $env:REPO.TrimEnd('\');" ^
  "$desktop = [Environment]::GetFolderPath('Desktop');" ^
  "$link = (New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path $desktop 'Qwen Trading Bot.lnk'));" ^
  "$link.TargetPath = Join-Path $env:SystemRoot 'System32\wscript.exe';" ^
  "$link.Arguments = '\"' + (Join-Path $repo 'launch_dashboard_silent.vbs') + '\"';" ^
  "$link.WorkingDirectory = $repo;" ^
  "$link.IconLocation = (Join-Path $env:SystemRoot 'System32\imageres.dll') + ',144';" ^
  "$link.Description = 'Qwen trading bot dashboard (http://localhost:8501)';" ^
  "$link.Save();" ^
  "Write-Host ('Shortcut created: ' + $link.FullName)"
if errorlevel 1 (
    echo Could not create the shortcut.
    pause
    exit /b 1
)
