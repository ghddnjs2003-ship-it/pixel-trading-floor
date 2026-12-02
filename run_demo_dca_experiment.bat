@echo off
setlocal
cd /d "%~dp0"
chcp 65001 >nul

echo ============================================================
echo  EXPERIMENTAL BOX-AI 1-4 DCA MODE - Bybit Demo ONLY - NO REAL MONEY
echo  Strategy B: 1H box + 5m RSI14 / BB 20, 2.0s / EMA 20-50-200
echo  Entry: Gemini argues BULL vs BEAR first, then LONG / SHORT / HOLD.
echo  No AI key or AI error: technical box score takes over.
echo  Account: Bybit Demo Trading - api-demo.bybit.com - mock USDT only.
echo  1st entry: 13%% of available margin, leverage 50x - adjustable 1-50x.
echo  Take profit: margin +10%% - at 50x that is price +0.20%% - full exit.
echo    Optional 2-step split with --split-tp: +10%% half, break-even stop,
echo    +20%% for the rest. Small size below exchange minimum: full +10%%.
echo  Loss cap: 15%% of the round capital - any stage 1 to 4 closes at once,
echo    and a STOP sits at that price when it is inside the liquidation level.
echo  DCA 2nd/3rd/4th: margin -25%%/-40%%/-60%% with RSI14 / BB 20, 2.5s
echo                   force line -40%%/-60%%/-80%%, add 15%%/33%%/100%%
echo  4th stage auto stop: 90%% of avg-to-liquidation distance.
echo  No position: checks every 30 seconds. Position open: price every 5 sec.
echo  A status line prints every minute.
echo  Ctrl+C stops the loop. An open position keeps its TP/SL at Bybit.
echo.
echo  Dry run without orders:   run_demo_dca_experiment.bat --mock
echo  Original rich entry:      run_demo_dca_experiment.bat --strategy rich
echo  Two-step take profit:     run_demo_dca_experiment.bat --split-tp
echo  Loss cap off - not advised: run_demo_dca_experiment.bat --max-loss-pct 0
echo  Demo balance needed: ~50 USDT. Symbol: ETHUSDT default / SOLUSDT / BTCUSDT.
echo  Do NOT run run_testnet_auto.bat or run_demo_ai_experiment.bat at the
echo  same time - one demo account, one engine.
echo ============================================================
echo.

where python >nul 2>nul
if errorlevel 1 (
  echo [ERROR] Python not found.
  echo         Install Python 3.10 or newer and check "Add python.exe to PATH".
  echo.
  pause
  exit /b 1
)

if not exist "backend\.env" (
  echo [INFO] backend\.env is missing - copying backend\.env.example.
  copy "backend\.env.example" "backend\.env" >nul
  echo [INFO] Open backend\.env and fill BYBIT_API_KEY / BYBIT_API_SECRET for Demo Trading,
  echo        then run this again. Without keys it runs in mock mode.
  echo.
  pause
  exit /b 1
)

echo [INFO] Starting the loop - no position: 30s, position open: 5s price watch.
echo.
python -m backend.demo_dca_experiment --loop %*
set CODE=%ERRORLEVEL%
echo.
if not "%CODE%"=="0" echo [ERROR] It stopped with code %CODE%. Read the messages above.
echo [INFO] Stopped. Your open position - if any - still has its TP/SL at Bybit.
pause
