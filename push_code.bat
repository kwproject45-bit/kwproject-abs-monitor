@echo off
rem After overwriting files from an update zip: upload the new code (and data) to GitHub.
cd /d "%~dp0"
if not exist .git (echo This folder is not linked to GitHub. & pause & exit /b 1)
git checkout -- logs >nul 2>&1
git pull --rebase --autostash
git add -A
git diff --cached --quiet && (echo Nothing to upload. & pause & exit /b 0)
git -c user.name="abs-monitor-pc" -c user.email="abs-monitor-pc@users.noreply.github.com" commit -m "code: updated %date%"
git push
if errorlevel 1 (echo UPLOAD FAILED - see the messages above.) else (echo Uploaded.)
pause
