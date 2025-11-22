@echo off
TITLE Building Remote Desktop App

echo ========================================================
echo  STEP 1: Installing/Verifying Dependencies
echo ========================================================
:: Ensure we have the necessary libraries
pip install opencv-python mss pyautogui pyaudio pillow numpy pystray pynput pyinstaller

echo.
echo ========================================================
echo  STEP 2: Cleaning Old Builds
echo ========================================================
rmdir /s /q build
rmdir /s /q dist
del /q *.spec

echo.
echo ========================================================
echo  STEP 3: Building EXE (This may take a minute...)
echo ========================================================

:: Command flattened to single line to prevent syntax errors
pyinstaller --noconsole --onefile --name="RemoteDesktop" --hidden-import=pynput.keyboard._win32 --hidden-import=pynput.mouse._win32 --hidden-import=pystray._win32 --collect-all mss --collect-all pystray --collect-all PIL p2p_remote_desktop.py

echo.
echo ========================================================
echo  BUILD COMPLETE
echo ========================================================
echo.
echo Your file is located in the 'dist' folder:
echo dist\RemoteDesktop.exe
echo.
pause