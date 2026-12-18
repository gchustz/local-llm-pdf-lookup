@echo off
rem Builds the Windows program and its installer. Run it in the folder that holds app, venv, llama and nsis-3.13.
rem Set APP to another folder with the code when jobs are running from app.
if not defined APP set APP=app
set PYTHONUTF8=1
set LLAMA=%CD%\llama\b13335
if exist "build\dist\PDF Library" rmdir /s /q "build\dist\PDF Library"
venv\Scripts\pyinstaller --noconfirm --distpath build\dist --workpath build\work %APP%\packaging\pdfrag.spec > build.log 2>&1 || exit /b 1
"build\dist\PDF Library\_internal\llama\llama-server.exe" --version >> build.log 2>&1 || (echo the packaged llama-server does not start& exit /b 1)
nsis-3.13\makensis /V2 /DDIST="%CD%\build\dist\PDF Library" /DOUT="%CD%\build\PDF-Library-Setup.exe" %APP%\packaging\installer.nsi >> build.log 2>&1 || exit /b 1
rem The portable copy: the same folder with portable.txt beside the program, zipped. It keeps everything in "data" next to the program.
copy /y %APP%\packaging\portable.txt "build\dist\PDF Library\portable.txt" >nul || exit /b 1
if exist build\PDF-Library-Portable.zip del build\PDF-Library-Portable.zip
tar -a -c -f build\PDF-Library-Portable.zip -C build\dist "PDF Library" >> build.log 2>&1
del "build\dist\PDF Library\portable.txt"
echo build ended with %ERRORLEVEL%
