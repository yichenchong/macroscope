Target amd64-unicode
RequestExecutionLevel user
SetCompressor /SOLID lzma
!include "LogicLib.nsh"
!include "MUI2.nsh"

!ifndef VERSION
!define VERSION "0.2.0"
!endif

Name "Macroscope"
OutFile "../dist/Macroscope-Setup.exe"
InstallDir "$LOCALAPPDATA\Programs\Macroscope"
ShowInstDetails show
ShowUninstDetails show
!define UNINSTALL_KEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\Macroscope"
!define RUN_KEY "Software\Microsoft\Windows\CurrentVersion\Run"
Var InstanceMutex
Var Manifest

!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_COMPONENTS
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "English"

Section "Macroscope (required)" MainSection
  SectionIn RO
  ; Always use our fixed per-user destination, never a registry or /D path.
  StrCpy $INSTDIR "$LOCALAPPDATA\Programs\Macroscope"
  CreateDirectory "$INSTDIR"
  Call RemovePayload
  InitPluginsDir
  SetOutPath "$PLUGINSDIR\payload"
  File /r "../dist/Macroscope/*"
  SetOutPath "$INSTDIR"
  ClearErrors
  FileOpen $Manifest "$INSTDIR\installed-files.txt" w
  IfErrors install_failed
  Push ""
  Call InstallPayload
  FileClose $Manifest
  WriteUninstaller "$INSTDIR\Uninstall.exe"
  CreateDirectory "$SMPROGRAMS\Macroscope"
  CreateShortcut "$SMPROGRAMS\Macroscope\Macroscope.lnk" "$INSTDIR\app\Macroscope.exe"
  CreateShortcut "$SMPROGRAMS\Macroscope\Uninstall Macroscope.lnk" "$INSTDIR\Uninstall.exe"
  WriteRegStr HKCU "${UNINSTALL_KEY}" "DisplayName" "Macroscope"
  WriteRegStr HKCU "${UNINSTALL_KEY}" "DisplayVersion" "${VERSION}"
  WriteRegStr HKCU "${UNINSTALL_KEY}" "Publisher" "Macroscope"
  WriteRegStr HKCU "${UNINSTALL_KEY}" "InstallLocation" "$INSTDIR"
  WriteRegStr HKCU "${UNINSTALL_KEY}" "DisplayIcon" "$INSTDIR\app\Macroscope.exe"
  WriteRegStr HKCU "${UNINSTALL_KEY}" "UninstallString" '$\"$INSTDIR\Uninstall.exe$\"'
  WriteRegStr HKCU "${UNINSTALL_KEY}" "QuietUninstallString" '$\"$INSTDIR\Uninstall.exe$\" /S'
  WriteRegDWORD HKCU "${UNINSTALL_KEY}" "NoModify" 1
  WriteRegDWORD HKCU "${UNINSTALL_KEY}" "NoRepair" 1
  Goto install_done
install_failed:
  SetErrorLevel 3
  IfSilent +2
  MessageBox MB_OK|MB_ICONSTOP "Macroscope could not write its installation files. Close applications using the installation folder and try again."
  Abort
install_done:
SectionEnd

Section /o "Start at sign-in" StartupSection
  WriteRegStr HKCU "${RUN_KEY}" "Macroscope" '$\"$INSTDIR\app\Macroscope.exe$\"'
SectionEnd

; Copy only packaged files, recording exactly what belongs to this installation.
; Directory records follow their contents, so uninstall needs no recursive delete.
Function InstallPayload
  Exch $0
  Push $1
  Push $2
  CreateDirectory "$INSTDIR\app\$0"
  FindFirst $1 $2 "$PLUGINSDIR\payload\$0\*"
copy_next:
  StrCmp $2 "" copy_done
  StrCmp $2 "." copy_skip
  StrCmp $2 ".." copy_skip
  IfFileExists "$PLUGINSDIR\payload\$0\$2\*" copy_directory
  ClearErrors
  CopyFiles /SILENT /FILESONLY "$PLUGINSDIR\payload\$0\$2" "$INSTDIR\app\$0"
  IfErrors copy_failed
  FileWriteUTF16LE $Manifest "F|$INSTDIR\app\$0\$2$\r$\n"
  IfErrors copy_failed
  Goto copy_skip
copy_directory:
  Push "$0\$2"
  Call InstallPayload
copy_skip:
  FindNext $1 $2
  Goto copy_next
copy_done:
  StrCmp $0 "" copy_finish
  ClearErrors ; FindNext signals end of enumeration via the error flag.
  FileWriteUTF16LE $Manifest "D|$INSTDIR\app\$0$\r$\n"
  IfErrors copy_failed
copy_finish:
  FindClose $1
  Pop $2
  Pop $1
  Pop $0
  Return
copy_failed:
  FindClose $1
  FileClose $Manifest
  SetErrorLevel 3
  IfSilent +2
  MessageBox MB_OK|MB_ICONSTOP "Macroscope could not copy its files. Close applications using the installation folder and try again."
  Abort
FunctionEnd

!macro PayloadRemoval PREFIX
Function ${PREFIX}RemovePayload
  Push $0
  Push $1
  Push $2
  Push $3
  Push $4
  Push $5
  ; Reject manifest entries outside the fixed application payload directory.
  GetFullPathName $4 "$INSTDIR\app"
  StrCpy $4 "$4\"
  StrLen $5 $4
  ClearErrors
  FileOpen $0 "$INSTDIR\installed-files.txt" r
  IfErrors remove_done
remove_next:
  ClearErrors
  FileReadUTF16LE $0 $1
  IfErrors remove_close
  StrCpy $2 $1 1
  StrCpy $1 $1 -2
  StrCpy $1 $1 "" 2
  GetFullPathName $3 $1
  StrCpy $1 $3 $5
  StrCmp $1 $4 0 remove_next
  StrCmp $2 "F" remove_file
  StrCmp $2 "D" 0 remove_next
  RMDir "$3"
  Goto remove_next
remove_file:
  IfFileExists "$3" 0 remove_next
  ClearErrors
  Delete "$3"
  IfErrors remove_failed
  Goto remove_next
remove_close:
  FileClose $0
  Delete "$INSTDIR\installed-files.txt"
  RMDir "$INSTDIR\app"
remove_done:
  Pop $5
  Pop $4
  Pop $3
  Pop $2
  Pop $1
  Pop $0
  Return
remove_failed:
  FileClose $0
  SetErrorLevel 3
  IfSilent +2
  MessageBox MB_OK|MB_ICONSTOP "Some Macroscope files are in use. Close applications using the installation folder and try again."
  Abort
FunctionEnd
!macroend
!insertmacro PayloadRemoval ""
!insertmacro PayloadRemoval "un."

; Holding the application's exact mutex also prevents a launch during changes.
!macro InstanceGuard PREFIX
Function ${PREFIX}.onInit
  SetShellVarContext current
  StrCpy $InstanceMutex 0
  !if "${PREFIX}" == "un"
    StrCmp $INSTDIR "$LOCALAPPDATA\Programs\Macroscope" valid_location
    SetErrorLevel 4
    IfSilent +2
    MessageBox MB_OK|MB_ICONSTOP "Run the uninstaller from the original Macroscope installation folder."
    Abort
valid_location:
  !else
    StrCpy $INSTDIR "$LOCALAPPDATA\Programs\Macroscope"
  !endif
mutex_retry:
  System::Call 'kernel32::CreateMutexW(p 0, i 0, w "Local\Macroscope.Desktop.Instance") p .r0 ?e'
  Pop $1
  StrCmp $0 0 mutex_error
  StrCmp $1 183 mutex_busy
  StrCpy $InstanceMutex $0
  Return
mutex_busy:
  System::Call 'kernel32::CloseHandle(p r0)'
  IfSilent mutex_error
  MessageBox MB_RETRYCANCEL|MB_ICONEXCLAMATION|MB_DEFBUTTON2 "Macroscope is running, or another installer is open. Exit Macroscope from its tray menu and close other installers, then choose Retry. Your macros and settings will not be changed." IDRETRY mutex_retry
mutex_error:
  SetErrorLevel 2
  Abort
FunctionEnd

Function ${PREFIX}.onGUIEnd
  StrCmp $InstanceMutex 0 +2
  System::Call 'kernel32::CloseHandle(p $InstanceMutex)'
FunctionEnd
!macroend
!insertmacro InstanceGuard ""
!insertmacro InstanceGuard "un"

Section "Uninstall"
  Call un.RemovePayload
  Delete "$SMPROGRAMS\Macroscope\Macroscope.lnk"
  Delete "$SMPROGRAMS\Macroscope\Uninstall Macroscope.lnk"
  RMDir "$SMPROGRAMS\Macroscope"
  DeleteRegValue HKCU "${RUN_KEY}" "Macroscope"
  DeleteRegKey HKCU "${UNINSTALL_KEY}"
  Delete "$INSTDIR\Uninstall.exe"
  RMDir "$INSTDIR"
SectionEnd
