; Windows installer, for one user, without administrator rights.
; Build:  makensis /DDIST="build\dist\PDF Library" /DOUT="build\PDF-Library-Setup.exe" app\packaging\installer.nsi
Unicode true
!include "MUI2.nsh"
!include "FileFunc.nsh"
!define NAME "PDF Library"
!define KEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\PDFLibrary"
!define VERSION "0.2.3-beta"
!define VERSION4 "0.2.3.0"

Name "${NAME}"
Caption "${NAME} ${VERSION} Setup"
UninstallCaption "${NAME} ${VERSION} Uninstall"
VIProductVersion "${VERSION4}"
VIAddVersionKey "ProductName" "${NAME}"
VIAddVersionKey "ProductVersion" "${VERSION}"
VIAddVersionKey "FileVersion" "${VERSION}"
VIAddVersionKey "FileDescription" "${NAME} ${VERSION} Setup"
VIAddVersionKey "LegalCopyright" " "
OutFile "${OUT}"
RequestExecutionLevel user
InstallDir "$LOCALAPPDATA\Programs\${NAME}"
InstallDirRegKey HKCU "${KEY}" "InstallLocation"
SetCompressor /SOLID lzma
BrandingText " "

!define MUI_WELCOMEPAGE_TEXT "This installs ${NAME} ${VERSION} for you alone. It searches your PDFs and answers questions about them, on this computer only.$\r$\n$\r$\nThe language models (9.5 GB) are not part of this installer. The app asks before it downloads them.$\r$\n$\r$\nIt needs an NVIDIA graphics card (GeForce RTX 20 series or newer) with NVIDIA driver 580 or newer; written answers need 10 GB of graphics memory."
!define MUI_FINISHPAGE_RUN "$INSTDIR\${NAME}.exe"
!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "English"

!macro CloseApp
  ; A running copy keeps its files locked.
  nsExec::Exec 'taskkill /IM "${NAME}.exe" /T /F'
  Pop $0
  Sleep 800
!macroend

Section
  !insertmacro CloseApp
  ; Only an earlier copy of this program is cleared away, never a folder that held something else.
  IfFileExists "$INSTDIR\Uninstall.exe" 0 +2
    RMDir /r "$INSTDIR\_internal"
  SetOutPath "$INSTDIR"
  File /r "${DIST}\*.*"
  WriteUninstaller "$INSTDIR\Uninstall.exe"
  CreateShortcut "$SMPROGRAMS\${NAME}.lnk" "$INSTDIR\${NAME}.exe"
  WriteRegStr HKCU "${KEY}" "DisplayName" "${NAME}"
  WriteRegStr HKCU "${KEY}" "DisplayVersion" "${VERSION}"
  WriteRegStr HKCU "${KEY}" "InstallLocation" "$INSTDIR"
  WriteRegStr HKCU "${KEY}" "DisplayIcon" "$INSTDIR\${NAME}.exe"
  WriteRegStr HKCU "${KEY}" "UninstallString" '"$INSTDIR\Uninstall.exe"'
  WriteRegStr HKCU "${KEY}" "QuietUninstallString" '"$INSTDIR\Uninstall.exe" /S'
  WriteRegDWORD HKCU "${KEY}" "NoModify" 1
  WriteRegDWORD HKCU "${KEY}" "NoRepair" 1
  ${GetSize} "$INSTDIR" "/S=0K" $0 $1 $2
  IntFmt $0 "0x%08X" $0
  WriteRegDWORD HKCU "${KEY}" "EstimatedSize" "$0"
SectionEnd

Section "Uninstall"
  !insertmacro CloseApp
  RMDir /r "$INSTDIR\_internal"
  Delete "$INSTDIR\${NAME}.exe"
  Delete "$INSTDIR\Uninstall.exe"
  RMDir "$INSTDIR"
  Delete "$SMPROGRAMS\${NAME}.lnk"
  DeleteRegKey HKCU "${KEY}"
  RMDir /r "$LOCALAPPDATA\pdfrag-open"
  IfFileExists "$LOCALAPPDATA\pdfrag\*.*" 0 done
  MessageBox MB_YESNO|MB_ICONQUESTION|MB_DEFBUTTON2 "Also delete your library index, your read marks and the downloaded models?$\r$\n$\r$\nYour own PDF files stay where they are. Only copies of files that you dropped on the window are deleted." /SD IDNO IDNO done
  RMDir /r "$LOCALAPPDATA\pdfrag"
  done:
SectionEnd
