# Install the release before this one, use it, and update it as a person would: while its window is open and its
# background program runs. Only for the test machines of GitHub, as it changes the settings of the user.
#   update_check.ps1 SETUP
param([string] $setup)
$ErrorActionPreference = 'Stop'; $ProgressPreference = 'SilentlyContinue'
if (-not $env:GITHUB_ACTIONS) { throw 'only for the test machines of GitHub' }
$env:MSYSTEM = $null  # people do not have the tools that built it, and with them every program starts twice
$before, $hash = '0.8.0', '8d6bc6c446e3aee8a99564da393d96ac67d353cc29b2ab75e4bf1ea7dc1c676c'
$old, $log = "$env:RUNNER_TEMP\old-setup.exe", "$env:RUNNER_TEMP\update.log"
$exe, $settings = "$env:ProgramFiles\StowLock\StowLock.exe", "$env:LOCALAPPDATA\stowlock"
Invoke-WebRequest "https://github.com/agnibha11/StowLock/releases/download/v$before/StowLock-$before-setup.exe" -OutFile $old
if ((Get-FileHash $old).Hash -ne $hash) { throw 'not the expected file' }

function Install([string] $file) {
  $done = Start-Process $file '/VERYSILENT', '/SUPPRESSMSGBOXES', "/LOG=$log" -PassThru
  $null = $done.Handle  # otherwise there is no exit code
  if (-not $done.WaitForExit(120000) -or $done.ExitCode) { Get-Content $log -Tail 40; throw "installer: $($done.ExitCode)" }
  Start-Sleep 5
  (Get-Item $exe).VersionInfo.ProductVersion.Trim()
}

function Running { @(Get-Process StowLock -ErrorAction SilentlyContinue) }
function Show($programs) {
  $programs | ForEach-Object {
    "  $($_.Id) '$($_.MainWindowTitle)' $((Get-CimInstance Win32_Process -Filter "ProcessId=$($_.Id)").CommandLine)"
  }
}

$version = Install $old
"installed: $version"
if ($version -ne $before) { throw 'not the version before' }
$null = New-Item -ItemType Directory -Force $settings, "$env:USERPROFILE\Documents"
$plan = @{id = '918ba9b7'; type = 'backup'; name = 'Docs'; folder = 'Docs'; drive = 'U-1'; drive_label = 'Stick'
  computer = 'test (Windows)'; sources = @("$env:USERPROFILE\Documents"); excludes = @(); last_ok = $null; keep = 30
  schedule = @{every = '10min'; at = '18:00'; day = 'monday'; connect = $true}}
@{profile = @{name = 'Asha'; email = ''}; computer = 'test (Windows)'; jobs = @($plan)} | ConvertTo-Json -Depth 9 |
  Set-Content "$settings\config.json"  # as this version writes it
Set-ItemProperty HKCU:\Software\Microsoft\Windows\CurrentVersion\Run StowLock "`"$exe`" --background"
Start-Process $exe '--background'; Start-Process $exe; Start-Sleep 10
$first = Running; Show $first
if ($first.Count -ne 2 -or -not ($first.MainWindowTitle -eq 'StowLock')) { throw 'the version before does not run' }

$version = Install $setup
$env:PYTHONPATH = 'src'
$wanted = python -c 'import stowlock; print(stowlock.__version__)'
"updated: $version"
if ($version -ne $wanted) { throw "it should be $wanted" }
$second = Running; Show $second
if ($second.Count -ne 1) { throw 'only the background program should run now' }
if ($second.Id | Where-Object { $_ -in $first.Id }) { throw 'the version before is still running' }
Start-Process $exe; Start-Sleep 10
$third = Running; Show $third
if ($third.Count -ne 2 -or -not ($third.MainWindowTitle -eq 'StowLock')) { throw 'the window does not open' }
Get-Content "$settings\background.log" -ErrorAction SilentlyContinue | ForEach-Object { "  log: $_" }
if (Select-String Traceback "$settings\background.log" -Quiet) { throw 'the background program has a problem' }
python -c 'from stowlock import config; plan, = config.load()["jobs"]; print(plan); assert plan["schedule"]["connect"] and plan["schedule"]["every"] == "10min" and plan["keep"] == 30'
if ($LASTEXITCODE) { throw 'the plan is not the same' }

Start-Process "$env:ProgramFiles\StowLock\unins000.exe" '/VERYSILENT' -Wait; Start-Sleep 3
if (Running) { throw 'it still runs after it was removed' }
if (-not (Test-Path "$settings\config.json")) { throw 'the settings are gone' }
'PASSED'
