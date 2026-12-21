@echo off
chcp 65001 >nul
set PY=C:\Users\linqz\AppData\Local\Python\bin\python.exe
echo Starting Archo Studio at http://127.0.0.1:18788 ...
start "" http://127.0.0.1:18788
"%PY%" -X utf8 "d:\Archo Studio\engine\archo.py" ui
pause
