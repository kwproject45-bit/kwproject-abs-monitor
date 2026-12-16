@echo off
rem Used by Windows Task Scheduler: same as collect.bat but closes by itself when finished.
set ABS_AUTO=1
call "%~dp0collect.bat" %*
