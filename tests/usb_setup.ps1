# Get a disposable Windows test machine ready for usb_check.py: a virtual USB port, from a
# Microsoft-certified release of usbip-win2. Never run this on a computer that someone uses.
$ErrorActionPreference = 'Stop'; $ProgressPreference = 'SilentlyContinue'
if (-not $env:GITHUB_ACTIONS) { throw 'only for the test machines of GitHub' }
$setup = "$env:RUNNER_TEMP\usbip.exe"
Invoke-WebRequest https://github.com/vadimgrn/usbip-win2/releases/download/v.0.9.8.1/USBip-0.9.8.1-x64.exe -OutFile $setup
if ((Get-FileHash $setup).Hash -ne '38cad6d4432b52d5bb9409d9ad03b72fdffc4ada4cd3a48fbeca1a2752a8518a') { throw 'not the expected file' }
foreach ($try in 1..3) {  # it crashes now and then before it does anything
    $done = Start-Process $setup '/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART', '/SP-' -Wait -PassThru
    if ($done.ExitCode -ne -1073741819) { break }
}
if ($done.ExitCode) { throw "the virtual USB port was not installed: $($done.ExitCode)" }
& "$env:ProgramFiles\USBip\usbip.exe" port
