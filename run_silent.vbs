' Silent .bat launcher — invoked by scheduled tasks to suppress CMD window.
' Usage: wscript.exe run_silent.vbs "C:\path\to\script.bat"
Set objArgs = WScript.Arguments
If objArgs.Count < 1 Then
    WScript.Quit 1
End If
batPath = objArgs(0)
Set objShell = CreateObject("WScript.Shell")
' Run window style 0 = hidden, wait = True (so task knows when done)
objShell.Run """" & batPath & """", 0, True
