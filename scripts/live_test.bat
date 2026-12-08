@echo off
rem ============================================================
rem  live_test.bat  --  CODE-LIVE TEST (no real orders, no money)
rem  Runs the exact live trading machine (screen -> signal -> sizing
rem  -> exit) over HISTORICAL data via a simulated server + broker,
rem  one trading day at a time (point-in-time, no look-ahead), and
rem  opens the browser dashboard the live bot uses -- net worth, open
rem  positions, buy/sell orders, ranked watchlist -- updating as it
rem  replays. The run-picker on the page also shows every past run.
rem
rem  This is where you verify a strategy change BEFORE paper/cash.
rem  (A multi-month / 2-year run needs data.provider=alpaca in
rem   config/config.yaml; yfinance only serves ~60 days of 5-min bars.)
rem ============================================================
cd /d "%~dp0.."
set "PY=.venv\Scripts\python.exe"
set "PORT=8787"

if not exist "%PY%" (
    echo.
    echo   [ERROR] Python venv not found at %PY%
    echo   Create it first:  py -3.12 -m venv .venv  ^&^&  .venv\Scripts\python -m pip install -r requirements.txt
    echo.
    pause
    exit /b 1
)

echo ==================================================
echo    Live-code test  --  watch it trade in the browser
echo ==================================================
echo.
set "fromdate="
set /p "fromdate=Start date YYYY-MM-DD (blank = 2024-07-01): "
if "%fromdate%"=="" set "fromdate=2024-07-01"

echo.
echo [1/2] Backfilling the 5-min bars needed for the run (first time can take a while)...
"%PY%" -m src.main ingest --bars --from %fromdate%

rem Free the dashboard port in case a previous run left a dashboard behind (only kills a python listener).
powershell -NoProfile -Command "Get-NetTCPConnection -LocalPort %PORT% -State Listen -ErrorAction SilentlyContinue | ForEach-Object { $p = Get-Process -Id $_.OwningProcess -ErrorAction SilentlyContinue; if ($p -and $p.ProcessName -eq 'python') { Stop-Process -Id $p.Id -Force } }" >nul 2>&1

echo.
echo [2/2] Starting the live-code test from %fromdate% ...
echo The dashboard opens at  http://localhost:%PORT%  (served in THIS window)
echo (use the Pause / Resume / speed controls on the page; Ctrl-C here to stop.)
echo If asked "Terminate batch job (Y/N)?" after Ctrl-C, answer Y — this is a single process.
echo.
"%PY%" -m src.main live-test --record --watch --from %fromdate%

echo.
echo Live-test stopped.
pause
