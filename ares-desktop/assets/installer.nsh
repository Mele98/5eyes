; Ares -- Ergaenzungen zum NSIS-Installer von electron-builder.
; Wird automatisch eingebunden (build.directories.buildResources = "assets").
;
; E-1 (H-284): Der Installer legt bei jeder Installation eine Kopie von sich
; selbst unter %LOCALAPPDATA%\<paketname>-updater\installer.exe ab (Vorrat fuer
; den Auto-Updater). Die Deinstallation liess diesen Ordner liegen -- rund
; 230 MB ausserhalb des Installations- und des Datenordners, bei abgeschaltetem
; Auto-Update ohne jeden Zweck. Er wird beim Deinstallieren entfernt, nicht aber
; bei einem Update (dann ruft der neue Installer den alten Uninstaller auf und
; braucht den Vorrat weiter).
;
; Kundendaten bleiben unberuehrt: Datenbank, Sicherungen und Schluesselablagen
; (%USERPROFILE%\ares, %APPDATA%\Ares) werden nie geloescht
; (deleteAppDataOnUninstall = false; siehe PACKAGING.md, Abschnitt Deinstallation).

!macro customUnInstall
  ${ifNot} ${isUpdated}
    ; Electron verwendet immer das Benutzerprofil, auch bei Installation fuer alle.
    ${if} $installMode == "all"
      SetShellVarContext current
    ${endif}
    RMDir /r "$LOCALAPPDATA\${APP_PACKAGE_NAME}-updater"
    ${if} $installMode == "all"
      SetShellVarContext all
    ${endif}
  ${endif}
!macroend
