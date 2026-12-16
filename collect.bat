@echo off
rem Collect once. Progress is shown in this window and also saved to logs\collect.log.
rem If this folder is a git repository (GitHub is set up), the new data is pushed too.
rem   collect.bat                 (regular run)
rem   collect.bat --backfill 30   (any option of collector.build can be passed)
cd /d "%~dp0"
set PYTHONUTF8=1
title ABS monitor - collecting
python -m collector.build %*
if not exist .git goto done
git pull --rebase --autostash
git add data/store.json site/data.js
git diff --cached --quiet && goto done
git commit -m "data: collected on PC %date% %time:~0,5%"
git push
:done
echo.
echo Finished. Log: logs\collect.log
rem A scheduled run (collect_auto.bat) closes by itself; a double-click run waits for a key.
if not defined ABS_AUTO pause
