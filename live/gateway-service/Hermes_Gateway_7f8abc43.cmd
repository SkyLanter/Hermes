@echo off
rem Hermes Agent Gateway - Messaging Platform Integration
cd /d C:\hermes\home
set "HERMES_HOME=C:\hermes\home"
set "PYTHONIOENCODING=utf-8"
set "HERMES_GATEWAY_DETACHED=1"
set "HERMES_SUPERVISED_CHILD=1"
set "VIRTUAL_ENV=C:\Program Files\WindowsApps\NousResearchInc.HermesAgent_2026.8340.2061.0_x64__sznbd6dv1j3v4\app\resources\agent-payload\tools"
set "PYTHONPATH=C:\Program Files\WindowsApps\NousResearchInc.HermesAgent_2026.8340.2061.0_x64__sznbd6dv1j3v4\app\resources\agent-payload\hermes-agent;%PYTHONPATH%"
if not exist C:\Users\skyla\AppData\Local\Microsoft\WindowsApps\NousResearchInc.HermesAgent_sznbd6dv1j3v4\hermes.exe exit /b 0
C:\Users\skyla\AppData\Local\Microsoft\WindowsApps\NousResearchInc.HermesAgent_sznbd6dv1j3v4\hermes.exe gateway run
exit /b 0
