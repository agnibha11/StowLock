# Put libraries next to the installer, as a careless download folder could have them, and see that none is used.
# Then see that only administrators can change what it has unpacked and runs.
#   installer_check.ps1 SETUP
param([string] $setup)
$ErrorActionPreference = 'Stop'
$system = "$env:SystemRoot\SysWOW64"  # the installer is a 32-bit program

function Libraries([string] $program) {
  # Start a program, list what it and the programs it started have loaded, and end them.
  $begin = Get-Date
  $null = Start-Process $program
  Start-Sleep 8
  $mine = Get-Process | Where-Object { $_.Path -and $_.StartTime -ge $begin -and
    ($_.Path -eq $program -or $_.Path -like '*\is-*.tmp\*.tmp') }
  $mine | ForEach-Object { Write-Host "  $($_.Path): $($_.Modules.Count) libraries" }
  $mine.Modules.FileName
  $mine | Stop-Process -Force
}

$folder = Join-Path ([IO.Path]::GetTempPath()) "planted-$PID"
$null = New-Item -ItemType Directory $folder
$usual = @(Libraries (Get-Item $setup).FullName)
if ($usual.Count -lt 40) { throw "the installer did not open: $($usual.Count) libraries" }
Copy-Item $setup "$folder\setup.exe"
# A program without this care, to see that the trap works.
@'
using System;
using System.Runtime.InteropServices;
class Careless {
  [DllImport("msimg32.dll")] static extern bool TransparentBlt(
    IntPtr to, int a, int b, int c, int d, IntPtr from, int e, int f, int g, int h, uint color);
  static void Main() { TransparentBlt(IntPtr.Zero, 0, 0, 0, 0, IntPtr.Zero, 0, 0, 0, 0, 0); System.Threading.Thread.Sleep(30000); }
}
'@ | Set-Content "$folder\careless.cs"
& "$env:SystemRoot\Microsoft.NET\Framework\v4.0.30319\csc.exe" /nologo /target:winexe /platform:x86 "/out:$folder\careless.exe" "$folder\careless.cs"
$names = @($usual | ForEach-Object { Split-Path $_ -Leaf }) + 'version.dll',
  'dwmapi.dll', 'uxtheme.dll', 'userenv.dll', 'cryptbase.dll', 'profapi.dll', 'propsys.dll', 'netapi32.dll',
  'textshaping.dll', 'msimg32.dll', 'winspool.drv', 'apphelp.dll' | Sort-Object -Unique
foreach ($name in $names) { if (Test-Path "$system\$name") { Copy-Item "$system\$name" $folder } }
"planted: $((Get-ChildItem $folder -Include *.dll, *.drv -Recurse).Count)"
$taken = @(Libraries "$folder\setup.exe" | Where-Object { $_ -like "$folder\*" -and $_ -notlike '*.exe' })
$careless = @(Libraries "$folder\careless.exe" | Where-Object { $_ -like "$folder\*" -and $_ -notlike '*.exe' })
"the installer took: $taken"
"another program took: $careless"
if (-not $careless) { throw 'the trap itself does not work' }
if ($taken) { throw 'the installer used a planted library' }
$null = Start-Process $setup
Start-Sleep 6
$unpacked = @(Get-Process | Where-Object { $_.Path -like '*\is-*.tmp\*.tmp' })
if (-not $unpacked) { throw 'the installer did not unpack itself' }
$rules = @($unpacked | ForEach-Object { (Get-Acl (Split-Path $_.Path)).Access } | Where-Object { $_.AccessControlType -eq 'Allow' })
$unpacked | Stop-Process -Force
$rules | ForEach-Object { "  $($_.IdentityReference): $($_.FileSystemRights)" }
$open = @($rules | Where-Object { ($_.FileSystemRights.value__ -band 0x500D0156) -and  # write, delete, change who may do that
  $_.IdentityReference.Translate([Security.Principal.SecurityIdentifier]).Value -notin 'S-1-5-32-544', 'S-1-5-18' })
if ($open) { throw 'others can change the unpacked installer' }
'PASSED'
