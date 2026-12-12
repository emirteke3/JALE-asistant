Set WshShell = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")
scriptDir = fso.GetParentFolderName(WScript.ScriptFullName)
rootDir = fso.GetParentFolderName(scriptDir)
WshShell.CurrentDirectory = rootDir
venvPy = rootDir & "\.venv\Scripts\pythonw.exe"
If fso.FileExists(rootDir & "\JALE.exe") Then
    WshShell.Run """" & rootDir & "\JALE.exe"" --background", 0, False
ElseIf fso.FileExists(venvPy) Then
    WshShell.Run """" & venvPy & """ """ & rootDir & "\jale_main.py"" --background", 0, False
Else
    WshShell.Run "pythonw.exe """ & rootDir & "\jale_main.py"" --background", 0, False
End If
