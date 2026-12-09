@echo off
chcp 65001 > nul
cd /d "%~dp0"
powershell -NoProfile -Command "$s = (New-Object -ComObject WScript.Shell).CreateShortcut([Environment]::GetFolderPath('Desktop') + '\JARVIS.lnk'); $s.TargetPath = '%~dp0JARVIS.bat'; $s.WorkingDirectory = '%~dp0'; $s.WindowStyle = 7; $s.Save()"
echo 바탕화면에 JARVIS 바로가기를 만들었습니다. 이제 바탕화면의 JARVIS를 더블클릭하면 됩니다.
pause
