; Tauri's installer copies the new files over the old ones and only knows the files of its
; own version. Without this, files that a newer engine no longer has stay in place, are
; loaded together with the new ones, and are left behind by the uninstaller.
!macro REMOVE_ENGINE
  ; Only a folder that holds our engine: people can pick any folder to install into.
  ${If} ${FileExists} "$INSTDIR\resources\transfer-engine\transfer-engine.exe"
    !insertmacro CheckIfAppIsRunning "${MAINBINARYNAME}.exe" "${PRODUCTNAME}"
    ; The engine closes just after the app does, and holds its files until then.
    StrCpy $R4 0
    ${Do}
      RMDir /r "$INSTDIR\resources\transfer-engine"
      ${IfNot} ${FileExists} "$INSTDIR\resources\transfer-engine\*.*"
        ${Break}
      ${EndIf}
      IntOp $R4 $R4 + 1
      Sleep 250
    ${LoopUntil} $R4 >= 40
  ${EndIf}
!macroend

!macro REMOVE_MANAGED_TOOLS
  ; Updates run the uninstaller with /UPDATE; keep downloaded solvers and media tools across updates.
  ${If} $UpdateMode <> 1
    SetShellVarContext current
    ; Managed browser solvers & Node driver (clearcote, camoufox, node)
    RMDir /r "$LOCALAPPDATA\TransferManager\solvers"
    RMDir "$LOCALAPPDATA\TransferManager"
    ; Managed FFmpeg and yt-dlp / yt-dlp-ejs / gallery-dl updates
    RMDir /r "$APPDATA\${BUNDLEID}\media-tools"
  ${EndIf}
!macroend

!macro NSIS_HOOK_PREINSTALL
  !insertmacro REMOVE_ENGINE
!macroend

!macro NSIS_HOOK_PREUNINSTALL
  !insertmacro REMOVE_ENGINE
!macroend

!macro NSIS_HOOK_POSTUNINSTALL
  !insertmacro REMOVE_MANAGED_TOOLS
!macroend
