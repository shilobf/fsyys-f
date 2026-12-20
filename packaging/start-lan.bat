@echo off
rem Opens the budget system window and lets other computers on the internal network connect too.
rem The network address is shown in the window title.
cd /d "%~dp0"
start "" BudgetControl.exe --lan
