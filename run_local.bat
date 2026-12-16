@echo off
rem Collect on this PC (Korean network), then push to GitHub so the site is republished.
rem   run_local.bat                 (regular run)
rem   run_local.bat --backfill 60   (first run)
cd /d "%~dp0"
set PYTHONUTF8=1
git pull --rebase --autostash
python -m collector.build %*
if errorlevel 1 exit /b 1
git add data/store.json site/data.js
git diff --cached --quiet && (echo No changes. & exit /b 0)
git commit -m "data: collected on PC %date% %time:~0,5%"
git push
