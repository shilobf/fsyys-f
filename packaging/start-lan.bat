@echo off
rem Starts the budget system so other computers on the internal network can connect.
cd /d "%~dp0"
BudgetControl.exe --lan
pause
