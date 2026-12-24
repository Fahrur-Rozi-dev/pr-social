@echo off
cd /d "%~dp0"
pythonw follow_loop_ui.py 2>nul || python follow_loop_ui.py
