Set sh = CreateObject("WScript.Shell")
cmd = "powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -Command ""Start-Process -FilePath 'C:\Users\skyla\AppData\Local\Programs\Python\Python314\pythonw.exe' -ArgumentList 'C:\AI\device-router\worker.py' -Verb RunAs -WindowStyle Hidden"""
sh.Run cmd, 0, False
