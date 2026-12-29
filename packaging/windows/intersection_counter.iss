; Inno Setup script: builds IntersectionCounter-Setup-<version>.exe from dist\IntersectionCounter
; Build: iscc /DAppVersion=1.2.0 packaging\windows\intersection_counter.iss

#ifndef AppVersion
  #define AppVersion "1.2.0"
#endif

[Setup]
AppId={{8C4D91E2-3B74-4E8A-9F5C-7D12A6B0E421}
AppName=교차로 다방향 차량 카운터 (Intersection Counter)
AppVersion={#AppVersion}
AppPublisher=MinaryHub
AppPublisherURL=https://github.com/MinaryHub/intersection-counter
AppSupportURL=https://github.com/MinaryHub/intersection-counter/issues
AppUpdatesURL=https://github.com/MinaryHub/intersection-counter/releases
DefaultDirName={autopf}\IntersectionCounter
DefaultGroupName=Intersection Counter
OutputDir=..\..\dist
OutputBaseFilename=IntersectionCounter-Setup-{#AppVersion}
Compression=lzma2/ultra64
SolidCompression=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
WizardStyle=modern
SetupIconFile=..\..\assets\app.ico
UninstallDisplayIcon={app}\IntersectionCounter.exe
PrivilegesRequiredOverridesAllowed=dialog

[Languages]
#if FileExists(AddBackslash(CompilerPath) + "Languages\Korean.isl")
Name: "korean"; MessagesFile: "compiler:Languages\Korean.isl"
#elif FileExists(AddBackslash(CompilerPath) + "Languages\Unofficial\Korean.isl")
Name: "korean"; MessagesFile: "compiler:Languages\Unofficial\Korean.isl"
#endif
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Files]
Source: "..\..\dist\IntersectionCounter\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\교차로 차량 카운터"; Filename: "{app}\IntersectionCounter.exe"
Name: "{group}\{cm:UninstallProgram,교차로 차량 카운터}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\교차로 차량 카운터"; Filename: "{app}\IntersectionCounter.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\IntersectionCounter.exe"; Description: "{cm:LaunchProgram,교차로 차량 카운터}"; Flags: nowait postinstall skipifsilent
; 인앱 자동 업데이트(/VERYSILENT) 완료 시 새 버전 즉시 자동 재실행
Filename: "{app}\IntersectionCounter.exe"; Flags: nowait skipifnotsilent
