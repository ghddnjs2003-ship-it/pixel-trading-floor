@echo off
setlocal
cd /d "%~dp0"
chcp 65001 >nul

echo ============================================================
echo  DEMO DELTA MODE - 1h EMA12/26 + volume delta (Bybit Sandbox ONLY)
echo  NO REAL MONEY. Account: Bybit Demo Trading (api-demo.bybit.com), mock USDT only.
echo  Rule: EMA12/26 cross + 6-bar volume delta confirmation, 2ATR stop,
echo        exit on the opposite cross (no AI calls in this mode).
echo  Safety: 3%% risk per trade (halved on high volatility), leverage 3x max,
echo          liquidation-distance guard, 4 entries per day, 10%% daily loss switch.
echo  Checks at each 1h bar close +60s. A status line prints every minute.
echo  Records are separate from the AI mode: data/demo_ai_experiment_*delta*
echo  Dry run without orders: run_demo_delta_experiment.bat --mock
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

echo [INFO] Starting the 1-hour delta loop (1-minute status). First scan runs now.
echo.
python -m backend.demo_ai_experiment --mode delta --loop %*
set CODE=%ERRORLEVEL%
echo.
if not "%CODE%"=="0" echo [ERROR] It stopped with code %CODE%. Read the messages above.
echo [INFO] Stopped. Your open position (if any) still has its stop/TP at Bybit.
pause
