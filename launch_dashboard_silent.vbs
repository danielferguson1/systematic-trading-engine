' Runs launch_dashboard.bat with no console window (window style 0) and returns at once.
' The Desktop shortcut made by create_desktop_shortcut.bat points here.
Set fso = CreateObject("Scripting.FileSystemObject")
folder = fso.GetParentFolderName(WScript.ScriptFullName)
Set shell = CreateObject("WScript.Shell")
shell.CurrentDirectory = folder
shell.Run """" & folder & "\launch_dashboard.bat""", 0, False
