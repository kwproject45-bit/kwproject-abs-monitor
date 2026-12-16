@echo off
rem Register collect_auto.bat in Windows Task Scheduler: weekdays at 12:00 and 18:00.
rem Double-click once. Run again after moving this folder.
schtasks /Create /F /TN "ABS-Monitor-1200" /TR "\"%~dp0collect_auto.bat\"" /SC WEEKLY /D MON,TUE,WED,THU,FRI /ST 12:00
schtasks /Create /F /TN "ABS-Monitor-1800" /TR "\"%~dp0collect_auto.bat\"" /SC WEEKLY /D MON,TUE,WED,THU,FRI /ST 18:00
echo.
echo Done. To check: schtasks /Query /TN "ABS-Monitor-1200"
pause
