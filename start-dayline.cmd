@echo off
setlocal
if not defined DAYLINE_PYTHON set "DAYLINE_PYTHON=python"
"%DAYLINE_PYTHON%" -B "%~dp0dayline.py"
exit /b %errorlevel%
