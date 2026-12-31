' Hermes device-router worker startup: NON-ELEVATED in the normal interactive desktop session.
' Do NOT request elevation here: an elevated worker is refused by the Hermes gateway
' (client_elevated), and a Scheduled Task worker runs inside a job object that refuses
' CREATE_BREAKAWAY_FROM_JOB (windows_breakaway_unavailable / WinError 5).
' ShellExecute with the default "open" verb keeps the worker at medium integrity in
' the logged-on user's desktop session, with no Task Scheduler job object.
' Launches worker.py directly with pythonw.exe; nothing else is started from here, and
' nothing is launched unless both pythonw.exe and worker.py exist.
Option Explicit
Dim sh, fso, py, worker
Set sh = CreateObject("Shell.Application")
Set fso = CreateObject("Scripting.FileSystemObject")
py = "C:\Users\skyla\AppData\Local\Programs\Python\Python314\pythonw.exe"
worker = "C:\AI\device-router\worker.py"
If fso.FileExists(worker) And fso.FileExists(py) Then
  sh.ShellExecute py, """" & worker & """", "C:\AI\device-router", "open", 0
End If
