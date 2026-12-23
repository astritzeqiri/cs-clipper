' Starts start-server.ps1 with no window (nothing on screen to close or Ctrl+C by accident).
' Logs: data\server.log (requests) and data\server.err.log (startup, errors).
' Used by the "clipper server" logon task; run by hand with:  wscript start-server-hidden.vbs
Set fso = CreateObject("Scripting.FileSystemObject")
dir = fso.GetParentFolderName(WScript.ScriptFullName)
If Not fso.FolderExists(dir & "\data") Then fso.CreateFolder(dir & "\data")
cmd = "cmd.exe /c powershell -NoProfile -ExecutionPolicy Bypass -File """ & dir & "\start-server.ps1"" > """ & _
      dir & "\data\server.log"" 2> """ & dir & "\data\server.err.log"""
Set sh = CreateObject("WScript.Shell")
sh.CurrentDirectory = dir
sh.Run cmd, 0, False
