REM Always run from the folder this bat lives in, so the relative
REM del/rd/pyinstaller steps below never touch the caller's directory.
cd /d %~dp0

REM SRC = this folder (ends with \), OUT = finished build inside the project.
REM OUT is a subfolder of dist\ because PyInstaller writes dist\radioterminal and
REM dist\waterfall_monitor itself; dist\ is emptied at the start of every build.
set SRC=%~dp0
set OUT=%SRC%dist\release

md old
RoboCopy %SRC% %SRC%old\ *.py




REM ONE_DIR
del radioterminal.spec
rd /S /Q  __pycache__
rd /S /Q dist
rd /S /Q build

REM UPX shrinks the exe. Set UPX_DIR to your UPX folder before running this file,
REM e.g.  set UPX_DIR=C:\tools\upx-5.0.2-win64   - without it PyInstaller builds without UPX.
set UPXARG=
if defined UPX_DIR set UPXARG=--upx-dir "%UPX_DIR%"

pyinstaller --onedir %UPXARG% ^
  --hidden-import=config ^
  --hidden-import=rt_wav --hidden-import=rt_polarity --hidden-import=rt_config_defaults ^
  --hidden-import=rt_menu --hidden-import=rt_modes --hidden-import=rt_rxtext --hidden-import=rt_rxview --hidden-import=rt_txplay ^
  --hidden-import=scamp_modem --hidden-import=scamp_protocol ^
  --hidden-import=olivia_modem --hidden-import=olivia_protocol --hidden-import=olivia_sync --hidden-import=olivia_sync_tones ^
  --hidden-import=css_modem --hidden-import=css_protocol --hidden-import=css_sync ^
  --hidden-import=fhss_modem --hidden-import=fhss_protocol --hidden-import=fhss_sync ^
  --hidden-import=ifkp_modem --hidden-import=ifkp_protocol --hidden-import=ifkp_psk --hidden-import=ifkp_sync ^
  --hidden-import=bs_modem --hidden-import=bs_protocol --hidden-import=bs_sync ^
  --hidden-import=rattlegram_modem --hidden-import=rattlegram_protocol --hidden-import=rattlegram_sync ^
  --hidden-import=rghf_modem --hidden-import=rghf_protocol --hidden-import=rghf_sync ^
  --hidden-import=rghfarq_modem --hidden-import=rghfarq_protocol --hidden-import=rghfarq_sync ^
  --hidden-import=fec_api --hidden-import=fec_viterbi --hidden-import=fec_rs --hidden-import=fec_golay ^
  --hidden-import=fec_turbo --hidden-import=fec_ldpc --hidden-import=fec_polar --hidden-import=fec_bch ^
  --hidden-import=fec_walsh --hidden-import=fec_deep ^
  --hidden-import=fec_fountain --hidden-import=fec_harq ^
  --hidden-import=rtty_modem --hidden-import=rtty_protocol ^
  --hidden-import=vgr4fsk_modem --hidden-import=vgr4fsk_protocol ^
  --hidden-import=lightfhss_modem --hidden-import=lightfhss_protocol --hidden-import=lightfhss_sync ^
  --hidden-import=wintor --hidden-import=wintor_modem ^
  --hidden-import=wintor_phy --hidden-import=wintor_phy_v2 --hidden-import=wintor_link ^
  --hidden-import=wintorfec --hidden-import=wintorfec_conv --hidden-import=wintorfec_modem ^
  --hidden-import=wintorfec_phy ^
  --hidden-import=rsid --hidden-import=hf_channel ^
  --hidden-import=waterfall_id --hidden-import=waterfall_id_font ^
  --hidden-import=cat_control --hidden-import=com_ptt ^
  --hidden-import=serial --hidden-import=serial.tools.list_ports ^
  --hidden-import=sounddevice --hidden-import=soundfile ^
  --hidden-import=scipy.signal --collect-submodules=scipy._external --hidden-import=matplotlib.backends.backend_tkagg ^
  --exclude-module=sklearn --exclude-module=pandas ^
  --exclude-module=torch --exclude-module=torchvision --exclude-module=torchaudio ^
  --exclude-module=sympy --exclude-module=networkx ^
  --exclude-module=jax --exclude-module=jaxlib --exclude-module=cupy --exclude-module=numexpr ^
  radioterminal.py
if %errorlevel% neq 0 (echo [ERROR] PyInstaller failed for radioterminal.py - build stopped & pause & exit /b 1)
pyinstaller --onedir %UPXARG% ^
  --hidden-import=config ^
  --hidden-import=sounddevice --hidden-import=pyqtgraph ^
  --collect-all=pyqtgraph ^
  --exclude-module=matplotlib --exclude-module=scipy ^
  --exclude-module=sklearn --exclude-module=pandas ^
  --exclude-module=torch --exclude-module=torchvision --exclude-module=torchaudio ^
  --exclude-module=sympy --exclude-module=networkx ^
  --exclude-module=jax --exclude-module=jaxlib --exclude-module=cupy --exclude-module=numexpr ^
  waterfall_monitor.py
if %errorlevel% neq 0 (echo [ERROR] PyInstaller failed for waterfall_monitor.py - build stopped & pause & exit /b 1)


REM /MIR mirrors the fresh build and deletes leftovers from older builds
robocopy %SRC%dist\radioterminal %OUT%\radioterminal /MIR
robocopy %SRC%dist\waterfall_monitor %OUT%\waterfall_monitor /MIR
robocopy %SRC% %OUT%\radioterminal config.py
fc /b %SRC%config.py %OUT%\radioterminal\config.py >nul || (echo [ERROR] config.py in the radioterminal folder is NOT equal to %SRC%config.py - build stopped & pause & exit /b 1)


REM To All_File
rd /S /Q %OUT%\All_File
robocopy %OUT%\waterfall_monitor %OUT%\All_File   /E /S
robocopy %OUT%\radioterminal %OUT%\All_File   /E /S
fc /b %SRC%config.py %OUT%\All_File\config.py >nul || (echo [ERROR] config.py in All_File is NOT equal to %SRC%config.py - build stopped & pause & exit /b 1)
REM User manual, technical description and changelog go next to the exe (zip + installer); they are in docs\ in the repo, skipped if docs\ is missing
if exist %SRC%docs\RadioTerminal_User_Manual.pdf robocopy %SRC%docs %OUT%\All_File RadioTerminal_User_Manual.pdf RadioTerminal_Technical_Description.pdf Read_me_Changelog.txt
REM With the PDFs the changelog must ship too; only the backup build sets RT_BACKUP_BUILD=1 (it ships the PDFs without it)
if exist %SRC%docs\RadioTerminal_User_Manual.pdf if not "%RT_BACKUP_BUILD%"=="1" if not exist "%OUT%\All_File\Read_me_Changelog.txt" (echo [ERROR] Read_me_Changelog.txt missing in All_File - build stopped & pause & exit /b 1)

REM -- Self-test of the finished exe, before zip and installer (rt_selftest.py). It runs on a
REM throw-away copy: the run writes settings and logs next to the exe, which must never ship.
REM neq 0 (not "errorlevel 1"): a crashed exe returns a negative code.
set ST=%OUT%\_selftest_copy
if exist "%ST%" rd /S /Q "%ST%"
if exist "%OUT%\selftest_report.txt" del "%OUT%\selftest_report.txt"
robocopy "%OUT%\All_File" "%ST%" /E >nul
"%ST%\radioterminal.exe" --selftest "%OUT%\selftest_report.txt"
if %errorlevel% neq 0 (echo [ERROR] self-test FAILED - see %OUT%\selftest_report.txt - build stopped & pause & exit /b 1)
"%ST%\radioterminal.exe" --smoke-close 15
if %errorlevel% neq 0 (echo [ERROR] window smoke test FAILED - build stopped & pause & exit /b 1)
rd /S /Q "%ST%"



REM There is no one-file build: a --onefile exe
REM unpacks everything to %TEMP%\_MEIxxxxx at every start. The folder build above starts
REM without unpacking; RadioTerminal_setup.iss turns it into one setup.exe for users.


REM -- Pack the finished build into a date-stamped zip for GitHub Release --
for /f %%d in ('powershell -NoProfile -Command "Get-Date -Format yyyy-MM-dd"') do set BDATE=%%d
REM System32 tar (bsdtar) writes zip natively and is far faster than Compress-Archive
REM Use * and not . : with . every entry starts with "./" and Windows Explorer shows the zip as empty
C:\Windows\System32\tar.exe -a -c -f "%OUT%\RadioTerminal_onedir_%BDATE%.zip" -C "%OUT%\All_File" *


REM -- Installer (Inno Setup 6 or 7; 7 wins). Skipped when ISCC.exe is not found --
for /f "tokens=3" %%v in ('findstr /b /c:"APP_VERSION = " radioterminal.py') do set APPVER=%%v
set ISCC=
if exist "%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe" set "ISCC=%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe"
if exist "%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe" set "ISCC=%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe"
if exist "%ProgramFiles%\Inno Setup 6\ISCC.exe" set "ISCC=%ProgramFiles%\Inno Setup 6\ISCC.exe"
if exist "%LOCALAPPDATA%\Programs\Inno Setup 7\ISCC.exe" set "ISCC=%LOCALAPPDATA%\Programs\Inno Setup 7\ISCC.exe"
if exist "%ProgramFiles(x86)%\Inno Setup 7\ISCC.exe" set "ISCC=%ProgramFiles(x86)%\Inno Setup 7\ISCC.exe"
if exist "%ProgramFiles%\Inno Setup 7\ISCC.exe" set "ISCC=%ProgramFiles%\Inno Setup 7\ISCC.exe"
if defined ISCC (
  "%ISCC%" /DAppVersion=%APPVER% "/DSourceDir=%OUT%\All_File" "/DOutputDir=%OUT%" RadioTerminal_setup.iss
) else (
  echo [INFO] Inno Setup 6/7 not found - RadioTerminal_setup_v%APPVER%.exe was not made.
)

echo.
echo Ready in dist\release\ :
echo   RadioTerminal_onedir_%BDATE%.zip      (folder build: exe + _internal, starts without unpacking)
if defined ISCC echo   RadioTerminal_setup_v%APPVER%.exe   (installs to %%LOCALAPPDATA%%\Programs\RadioTerminal)
echo Publish the zip and the setup exe as a GitHub Release.
