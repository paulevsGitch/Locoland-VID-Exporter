@echo off
setlocal

if "%~1"=="" (
    echo Usage: %~nx0 "folder_path"
    exit /b 1
)

if not exist "%~1\" (
    echo Error: Folder does not exist.
    exit /b 1
)

for %%F in ("%~1\*") do (
    if exist "%%~fF" (
        if /I not "%%~xF"==".vid" (
            if not "%%~aF"=="d" (
                del /f /q "%%~fF"
            )
        )
    )
)

echo Done.
endlocal