#requires -Version 5.1
<#
  Local inventory for your own DE maps. No network, archive extraction or game launch.
  .\Find-AoeMaps.ps1
  .\Find-AoeMaps.ps1 -Root 'D:\SteamLibrary\steamapps\common\AoE2DE'
  .\Find-AoeMaps.ps1 -Sample 'D:\Private\Test.aoe2scenario' -Build 188329
  Only -Sample makes a private copy. Keep the report local, as paths may contain account IDs.
#>
[CmdletBinding()]
param(
    [string[]]$Root = @(),
    [string[]]$Sample = @(),
    [ValidateRange(0, 2147483647)][int]$Build = 0,
    [string]$OutputRoot = (Join-Path ([Environment]::GetFolderPath('LocalApplicationData')) 'AOE2Sim\map-audit')
)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$ext = @('.aoe2scenario','.aoe2record','.rms','.rms2','.aoe2map','.mgz','.scx','.scn','.inc','.def')
$roots = @()
if ($Root.Count) {
    $roots += $Root
} elseif (!$Sample.Count) {
    $roots += Join-Path $env:USERPROFILE 'Games\Age of Empires 2 DE'
    $steam = (Get-ItemProperty -LiteralPath 'HKCU:\Software\Valve\Steam' -Name SteamPath -ErrorAction SilentlyContinue)
    $libraries = @()
    if ($null -ne $steam) {
        $libraries += $steam.SteamPath
        $vdf = Join-Path $steam.SteamPath 'steamapps\libraryfolders.vdf'
        if (Test-Path -LiteralPath $vdf -PathType Leaf) {
            foreach ($line in Get-Content -LiteralPath $vdf -Encoding UTF8) {
                if ($line -match '^\s*"path"\s*"([^"]+)"') { $libraries += $Matches[1].Replace('\\','\') }
            }
        }
    }
    foreach ($folder in ($libraries | Sort-Object -Unique)) {
        if ($folder -match '^[A-Za-z]:[\\/]') {
            $roots += Join-Path $folder 'steamapps\common\AoE2DE\resources\_common'
            $roots += Join-Path $folder 'steamapps\workshop\content\813780'
        }
    }
}
function Get-AoeMapRows([string]$Folder) {
    if (!(Test-Path -LiteralPath $Folder -PathType Container)) { return }
    if ((Get-Item -LiteralPath $Folder -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) { return }
    $pending = New-Object 'System.Collections.Generic.Stack[string]'
    $pending.Push((Get-Item -LiteralPath $Folder).FullName)
    while ($pending.Count) {
        $folderPath = $pending.Pop()
        $children = Get-ChildItem -LiteralPath $folderPath -Force -ErrorAction SilentlyContinue
        foreach ($entry in $children) {
            if ($entry.Attributes -band [IO.FileAttributes]::ReparsePoint) { continue }
            if ($entry.PSIsContainer) { $pending.Push($entry.FullName); continue }
            if ($ext -contains $entry.Extension -or $entry.Name -like '*.rms.zip') { $entry }
        }
    }
}
$files = @(
    foreach ($path in $roots) { Get-AoeMapRows $path }
    foreach ($path in $Sample) {
        $item = Get-Item -LiteralPath $path -Force
        if ($item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -or
            ($ext -notcontains $item.Extension -and $item.Name -notlike '*.rms.zip')) {
            throw "Please select a regular map, scenario or recorded game file: $path"
        }
        $item
    }
)
$chosen = @($Sample | ForEach-Object { (Get-Item -LiteralPath $_).FullName })
$dest = Join-Path $OutputRoot ((Get-Date -Format 'yyyyMMdd-HHmmss') + '-' + [Guid]::NewGuid().ToString('N').Substring(0,8))
New-Item -ItemType Directory -Path $dest -Force | Out-Null
$rows = @(
    foreach ($file in ($files | Sort-Object -Property FullName -Unique)) {
        $digest = $null
        $copy = $null
        if ($chosen -contains $file.FullName) {
            $digest = (Get-FileHash -Algorithm SHA256 -LiteralPath $file.FullName).Hash.ToLowerInvariant()
            $copy = $digest.Substring(0,16) + '-' + $file.Name
            $target = Join-Path $dest $copy
            if (!(Test-Path -LiteralPath $target)) { [IO.File]::Copy($file.FullName, $target, $false) }
            if ((Get-FileHash -LiteralPath $target -Algorithm SHA256).Hash -ne $digest) {
                throw "The selected file changed during capture. Please retry after saving."
            }
        }
        [pscustomobject]@{file=$file.FullName; bytes=$file.Length; modified=$file.LastWriteTimeUtc.ToString('o'); sha256=$digest; copy=$copy}
    }
)
$report = [ordered]@{
    format='aoe2.map-inventory.v1'; buildReportedByUser=$Build; files=$rows
    note='Keep this file private. For RMS retain its original folder and referenced files separately.'
}
$report | ConvertTo-Json -Depth 5 | Set-Content -Encoding UTF8 -LiteralPath (Join-Path $dest 'local-inventory.json')
Write-Output "Found $($rows.Count) candidates. Copied only the $($chosen.Count) explicitly selected file(s)."
$rows | Sort-Object -Property modified -Descending | Select-Object -First 15 -ExpandProperty file
Write-Output "Private local output: $dest"
