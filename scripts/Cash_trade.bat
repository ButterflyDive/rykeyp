@echo off
rem ============================================================
rem  Cash_trade.bat  --  REAL-MONEY trading (Alpaca LIVE account)
rem  *** THIS PLACES ORDERS WITH REAL MONEY on a funded Alpaca LIVE
rem  account. *** It flips execution.paper -> false in config, opens
rem  the live dashboard, then runs the autonomous loop. Requires your
rem  LIVE Alpaca keys in config/config.yaml. Read docs/ first.
rem  On Ctrl-C it also closes the dashboard so nothing is left running.
rem ============================================================
cd /d "%~dp0.."
set "PY=.venv\Scripts\python.exe"
set "PORT=8787"
set "DASHTITLE=TJL-Dashboard-%PORT%"

if not exist "%PY%" (
    echo.
    echo   [ERROR] Python venv not found at %PY%
    echo   Create it first:  py -3.12 -m venv .venv  ^&^&  .venv\Scripts\python -m pip install -r requirements.txt
    echo.
    pause
    exit /b 1
)

echo.
echo ########################################################################
echo ##  WARNING: REAL-MONEY / CASH TRADING                                 ##
echo ##  This will place live orders against your FUNDED Alpaca account.    ##
echo ##  You can lose real money. Make sure you have tested in paper first. ##
echo ########################################################################
echo.
set "confirm="
set /p "confirm=Type YES (all caps) to switch to REAL cash trading, anything else to cancel: "
if not "%confirm%"=="YES" (
    echo Cancelled. No changes made.
    pause
    exit /b 0
)

echo.
echo Switching config to CASH (Alpaca LIVE account, REAL money) ...
"%PY%" scripts\set_mode.py cash
if errorlevel 1 ( echo   [ERROR] could not update config. & pause & exit /b 1 )

rem Free the dashboard port in case a previous run left a dashboard behind (only kills a python listener).
powershell -NoProfile -Command "Get-NetTCPConnection -LocalPort %PORT% -State Listen -ErrorAction SilentlyContinue | ForEach-Object { $p = Get-Process -Id $_.OwningProcess -ErrorAction SilentlyContinue; if ($p -and $p.ProcessName -eq 'python') { Stop-Process -Id $p.Id -Force } }" >nul 2>&1

echo.
echo Opening the live dashboard at  http://localhost:%PORT%  (separate window) ...
start "%DASHTITLE%" "%PY%" -m src.main dashboard --serve --live --port %PORT%

echo.
echo Starting the REAL-MONEY trading loop. It idles until the US market opens.
echo Press Ctrl-C to stop. If asked "Terminate batch job (Y/N)?", answer N so the dashboard is closed too.
echo.
"%PY%" -m src.main run

rem Engine stopped -> close the dashboard window so no python process is left running.
taskkill /FI "WINDOWTITLE eq %DASHTITLE%" /T /F >nul 2>&1
echo.
echo Stopped the engine and closed the dashboard.
pause
