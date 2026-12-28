' Hermes device-router worker startup: NON-ELEVATED in the normal interactive desktop session.
' Do NOT request elevation here: an elevated worker is refused by the Hermes gateway
' (client_elevated), and a Scheduled Task worker runs inside a job object that refuses
' CREATE_BREAKAWAY_FROM_JOB (windows_breakaway_unavailable / WinError 5).
' ShellExecute with the default "open" verb keeps the worker at medium integrity in
' the logged-on user's desktop session, with no Task Scheduler job object.
' Prefers worker-startup.ps1 (readiness + non-elevated intake repair; passes
' -SkipGatewayStart because the HermesGateway logon task is the single gateway owner);
' falls back to a direct non-elevated pythonw launch of worker.py.
Option Explicit
Dim sh, fso, py, worker, runtime
Set sh = CreateObject("Shell.Application")
Set fso = CreateObject("Scripting.FileSystemObject")
py = "C:\Users\skyla\AppData\Local\Programs\Python\Python314\pythonw.exe"
worker = "C:\AI\device-router\worker.py"
runtime = "C:\AI\device-router\worker-startup.ps1"
If fso.FileExists(runtime) Then
  sh.ShellExecute "powershell.exe", "-NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass -File """ & runtime & """ -Mode Start -SkipGatewayStart -Json", "C:\AI\device-router", "open", 0
ElseIf fso.FileExists(worker) And fso.FileExists(py) Then
  sh.ShellExecute py, """" & worker & """", "C:\AI\device-router", "open", 0
End If