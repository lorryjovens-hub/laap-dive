; LAAP-dive 安装程序（NSIS，用户级，不需要管理员）
; 编译：python scripts/make_installer.py   （用 tauri 自带的 makensis）
; 安装完：开始菜单 + 桌面快捷方式 → pythonw launcher.py start（网关 8814 / 静态 8812 / 悬浮球窗口）
; 卸载：设置→应用 或 开始菜单里的「卸载 LAAP-dive」

Unicode true
RequestExecutionLevel user
Name "LAAP-dive"
OutFile "D:\LAAP\dist\LAAP-dive-setup.exe"
InstallDir "$LOCALAPPDATA\Programs\LAAP-dive"
InstallDirRegKey HKCU "Software\LAAP\LAAP-dive" "InstallDir"
SetCompressor zlib
ShowInstDetails show
ShowUninstDetails show

Page instfiles
UninstPage uninstConfirm
UninstPage instfiles

!define APP_VERSION "1.0.0"
!define UNINST_KEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\LAAP-dive"

Section "LAAP-dive"
  SetOutPath "$INSTDIR"
  ; 运行期产物不进安装包（截屏 200MB、webview 缓存 50MB、日志/聊天账）：包小四倍，也不把上一位的屏幕带进去
  File /r /x dive-shots /x skydive-ball-webview /x logs /x __pycache__ /x dive-tasks /x dive-workspace /x dive-generated /x dive-tools /x *.log /x *.pyc /x pids.json /x skydive-ball-window.json /x dive-screentok.json /x chat-log.jsonl /x *.key /x dive-profile.json /x _logs /x _scratch /x laap-hardware /x python.exe.WebView2 "D:\LAAP\dist\laap-dive\*.*"

  WriteUninstaller "$INSTDIR\LAAP-dive-uninstall.exe"

  CreateDirectory "$SMPROGRAMS\LAAP-dive"
  CreateShortCut "$SMPROGRAMS\LAAP-dive\LAAP-dive.lnk" "$INSTDIR\python\pythonw.exe" '"$INSTDIR\launcher.py" start' "$INSTDIR\web\laap-icon.png"
  CreateShortCut "$DESKTOP\LAAP-dive.lnk" "$INSTDIR\python\pythonw.exe" '"$INSTDIR\launcher.py" start' "$INSTDIR\web\laap-icon.png"
  CreateShortCut "$SMPROGRAMS\LAAP-dive\卸载 LAAP-dive.lnk" "$INSTDIR\LAAP-dive-uninstall.exe"

  WriteRegStr HKCU "Software\LAAP\LAAP-dive" "InstallDir" "$INSTDIR"
  WriteRegStr HKCU "${UNINST_KEY}" "DisplayName" "LAAP-dive"
  WriteRegStr HKCU "${UNINST_KEY}" "Publisher" "LAAP"
  WriteRegStr HKCU "${UNINST_KEY}" "DisplayVersion" "${APP_VERSION}"
  WriteRegStr HKCU "${UNINST_KEY}" "DisplayIcon" "$INSTDIR\web\laap-icon.png"
  WriteRegStr HKCU "${UNINST_KEY}" "InstallLocation" "$INSTDIR"
  WriteRegStr HKCU "${UNINST_KEY}" "UninstallString" '"$INSTDIR\LAAP-dive-uninstall.exe"'
  WriteRegStr HKCU "${UNINST_KEY}" "QuietUninstallString" '"$INSTDIR\LAAP-dive-uninstall.exe" /S'
  WriteRegDWORD HKCU "${UNINST_KEY}" "NoModify" 1
  WriteRegDWORD HKCU "${UNINST_KEY}" "NoRepair" 1
SectionEnd

Section "Uninstall"
  ; 先收进程：launcher.py stop 会按 pids.json / 端口把球、网关、静态页一起停掉
  IfFileExists "$INSTDIR\python\python.exe" 0 +2
    ExecWait '"$INSTDIR\python\python.exe" "$INSTDIR\launcher.py" stop'

  RMDir /r "$INSTDIR"
  Delete "$DESKTOP\LAAP-dive.lnk"
  RMDir /r "$SMPROGRAMS\LAAP-dive"
  DeleteRegKey HKCU "Software\LAAP\LAAP-dive"
  DeleteRegKey HKCU "${UNINST_KEY}"
SectionEnd
