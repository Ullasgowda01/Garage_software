; NSIS Installer Script for SWARNA GOWRI AUTO WORLD (Windows 10/11 x64, per-user install)
!include "MUI2.nsh"

!define APP_NAME "SWARNA GOWRI AUTO WORLD"
!define APP_SHORT "SwarnaGowriAutoWorld"
!define APP_VERSION "1.0.0"
!define INSTALL_SUBDIR "Programs\${APP_SHORT}"
!define UNINSTALL_KEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\${APP_SHORT}"
!define WEBVIEW2_REG_KEY "Software\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"

Name "${APP_NAME} v${APP_VERSION}"
OutFile "..\release\windows\SwarnaGowriAutoWorld_Setup.exe"
InstallDir "$LOCALAPPDATA\${INSTALL_SUBDIR}"
RequestExecutionLevel user
Unicode True

!define MUI_ICON "..\static\app_icon.ico"
!define MUI_UNICON "..\static\app_icon.ico"
!define MUI_ABORTWARNING

!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_COMPONENTS
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH

!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES

!insertmacro MUI_LANGUAGE "English"

Section "Main Application (Required)" SecMain
  SectionIn RO
  SetOutPath "$INSTDIR"
  File /r "..\dist\SwarnaGowriAutoWorld\*.*"
  File "..\dist\SwarnaGowriBackupMigration.exe"

  ; Check if Microsoft Edge WebView2 Runtime is already installed (HKLM WOW6432Node or HKCU)
  ReadRegStr $0 HKLM "SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}" "pv"
  StrCmp $0 "" 0 webview2_ok
  ReadRegStr $0 HKCU "${WEBVIEW2_REG_KEY}" "pv"
  StrCmp $0 "" 0 webview2_ok

  ; Compile-time optional inclusion of offline/bootstrapper WebView2 installer
  !if /FileExists "..\redist\MicrosoftEdgeWebview2Setup.exe"
    SetOutPath "$INSTDIR\redist"
    File "..\redist\MicrosoftEdgeWebview2Setup.exe"
    ExecWait '"$INSTDIR\redist\MicrosoftEdgeWebview2Setup.exe" /silent /install'
    SetOutPath "$INSTDIR"
  !endif

  webview2_ok:

  ; Start Menu shortcuts
  CreateDirectory "$SMPROGRAMS\${APP_NAME}"
  CreateShortCut "$SMPROGRAMS\${APP_NAME}\${APP_NAME}.lnk" "$INSTDIR\SwarnaGowriAutoWorld.exe" "" "$INSTDIR\SwarnaGowriAutoWorld.exe" 0
  CreateShortCut "$SMPROGRAMS\${APP_NAME}\Backup & Migration Utility.lnk" "$INSTDIR\SwarnaGowriBackupMigration.exe" "" "$INSTDIR\SwarnaGowriBackupMigration.exe" 0
  CreateShortCut "$SMPROGRAMS\${APP_NAME}\Uninstall ${APP_NAME}.lnk" "$INSTDIR\Uninstall.exe"

  ; Uninstaller & Add/Remove Programs registration (per-user HKCU)
  WriteUninstaller "$INSTDIR\Uninstall.exe"
  WriteRegStr HKCU "${UNINSTALL_KEY}" "DisplayName" "${APP_NAME}"
  WriteRegStr HKCU "${UNINSTALL_KEY}" "DisplayVersion" "${APP_VERSION}"
  WriteRegStr HKCU "${UNINSTALL_KEY}" "Publisher" "${APP_NAME}"
  WriteRegStr HKCU "${UNINSTALL_KEY}" "InstallLocation" "$INSTDIR"
  WriteRegStr HKCU "${UNINSTALL_KEY}" "DisplayIcon" "$INSTDIR\SwarnaGowriAutoWorld.exe"
  WriteRegStr HKCU "${UNINSTALL_KEY}" "UninstallString" '"$INSTDIR\Uninstall.exe"'
  WriteRegDWORD HKCU "${UNINSTALL_KEY}" "NoModify" 1
  WriteRegDWORD HKCU "${UNINSTALL_KEY}" "NoRepair" 1
SectionEnd

Section "Desktop Shortcut" SecDesktop
  CreateShortCut "$DESKTOP\${APP_NAME}.lnk" "$INSTDIR\SwarnaGowriAutoWorld.exe" "" "$INSTDIR\SwarnaGowriAutoWorld.exe" 0
SectionEnd

Section "Uninstall"
  ; Remove program files and shortcuts, NEVER touch %LOCALAPPDATA%\SwarnaGowriAutoWorld automatically
  RMDir /r "$INSTDIR"
  RMDir /r "$SMPROGRAMS\${APP_NAME}"
  Delete "$DESKTOP\${APP_NAME}.lnk"
  DeleteRegKey HKCU "${UNINSTALL_KEY}"

  MessageBox MB_YESNO|MB_ICONQUESTION "Do you want to KEEP your business database, invoices and backups in $LOCALAPPDATA\${APP_SHORT}?$\r$\n$\r$\nClick YES (Recommended) to preserve all customer and billing data.$\r$\nClick NO only if you want to permanently delete all local business data." IDYES keep_data
    RMDir /r "$LOCALAPPDATA\${APP_SHORT}"
  keep_data:
SectionEnd
