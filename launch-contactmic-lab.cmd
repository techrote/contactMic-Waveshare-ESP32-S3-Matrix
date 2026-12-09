@echo off
setlocal
set "CONTACTMIC_LAB_WORKSPACE=%LOCALAPPDATA%\ContactMicLab"
if not defined LOCALAPPDATA set "CONTACTMIC_LAB_WORKSPACE=%USERPROFILE%\ContactMicLab"
if exist "%~dp0ContactMicLab.exe" goto portable
if exist "%~dp0.contactmic-lab\Scripts\python.exe" goto python
echo ContactMic laboratory is not installed in this folder.
echo Run setup-contactmic-lab.ps1 with Python 3.11 or newer installed, or
echo extract the complete portable ContactMicLab package into this folder.
echo No device was opened.
exit /b 2

:portable
"%~dp0ContactMicLab.exe" --workspace "%CONTACTMIC_LAB_WORKSPACE%" %*
exit /b %errorlevel%

:python
"%~dp0.contactmic-lab\Scripts\python.exe" -m contactmic.lab_app --workspace "%CONTACTMIC_LAB_WORKSPACE%" %*
exit /b %errorlevel%
