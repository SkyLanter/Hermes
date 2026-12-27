' Hermes orchestrator self-looping tick autostart (replaces the once-a-minute HermesOrchTick task).
' Starts orchestrator/orch_loop.py hidden at logon. The loop watches orchestrator\inbox
' (new handoff planned in about a second) and still ticks every 8 s while idle.
' Regenerate this file with scripts\admin\orchestrator-loop\install-orch-loop.ps1.
Set sh = CreateObject("WScript.Shell")
py = "C:\Users\skyla\AppData\Local\Programs\Python\Python314\pythonw.exe"
script = "C:\AI\orchestrator-home\orchestrator\orch_loop.py"
args = "--root ""C:\AI\orchestrator-home"" --idle-interval 8 --manager-timeout 300"
sh.Run """" & py & """ """ & script & """ " & args, 0, False
