@echo off
rem Collect once. Progress is shown in this window and also saved to logs\collect.log.
rem If this folder is linked to GitHub (git repository), the new data is pushed and the site is republished.
rem   collect.bat                 (regular run)
rem   collect.bat --backfill 30   (any option of collector.build can be passed)
cd /d "%~dp0"
set PYTHONUTF8=1
title ABS monitor - collecting
python -m collector.build %*
if not exist .git goto done
echo.
echo Uploading to GitHub...
rem logs is not kept on GitHub: drop local changes to an old tracked log so the pull cannot conflict
git checkout -- logs >nul 2>&1
git pull --rebase --autostash
git add data/store.json site/data.js
git diff --cached --quiet && (echo No new data to upload. & goto done)
git -c user.name="abs-monitor-pc" -c user.email="abs-monitor-pc@users.noreply.github.com" commit -m "data: collected on PC %date% %time:~0,5%"
git push
if errorlevel 1 echo UPLOAD FAILED - see the messages above.
:done
echo.
echo Finished. Log: logs\collect.log
rem A scheduled run (collect_auto.bat) closes by itself; a double-click run waits for a key.
if not defined ABS_AUTO pause
