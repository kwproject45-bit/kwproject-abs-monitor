@echo off
rem Remove the scheduled tasks created by install_schedule.bat.
schtasks /Delete /F /TN "ABS-Monitor-1200"
schtasks /Delete /F /TN "ABS-Monitor-1800"
pause
