' YiSheng launcher - starts completely hidden (no console window at all)
' Double-click THIS file (or a shortcut pointing to it), not the .bat
Option Explicit
Dim fso, ws, dir, exe, log
Set fso = CreateObject("Scripting.FileSystemObject")
Set ws  = CreateObject("WScript.Shell")
dir = fso.GetParentFolderName(WScript.ScriptFullName)
If Not fso.FolderExists(dir & "\logs") Then fso.CreateFolder(dir & "\logs")
exe = dir & "\.venv\Scripts\pythonw.exe"
log = dir & "\logs\yisheng.log"
If Not fso.FileExists(exe) Then
    MsgBox "Missing runtime: " & exe, vbCritical, "YiSheng"
    WScript.Quit 1
End If
' 0 = hide the (already invisible) cmd shell too; logs go to yisheng.log
ws.Run "cmd /c """ & exe & """ """ & dir & "\main.py"" >> """ & log & """ 2>&1", 0, False
Set ws = Nothing
Set fso = Nothing
