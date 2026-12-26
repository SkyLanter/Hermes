Set sh = CreateObject("WScript.Shell")
cmd = "powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -Command ""Start-Process -FilePath 'C:\Users\skyla\AppData\Local\Syncthing\syncthing.exe' -ArgumentList 'serve','--home','C:\Users\skyla\AppData\Local\Syncthing','--no-browser' -Verb RunAs -WindowStyle Hidden"""
sh.Run cmd, 0, False
