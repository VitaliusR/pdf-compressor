@echo off
set PYTHONHOME=
set PYTHONPATH=
start "" "%~dp0runtime\pythonw.exe" -E -s "%~dp0app\pdf_compressor.py" %*
