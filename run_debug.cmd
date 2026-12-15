@echo off
cd /d "%~dp0"
"C:\Users\10990\.dsh\dsh-runtimes\dsh-primary-runtime\dependencies\python\python.exe" "%~dp0xk_macro.py"
if errorlevel 1 pause
