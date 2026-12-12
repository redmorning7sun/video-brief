# Sync video-assistant skill files into local ~/.agents/skills and ~/.codex/skills
param(
    [string]$TargetDir = (Join-Path $env:USERPROFILE '.agents\skills\video-assistant'),
    [string]$LegacyDir = (Join-Path $env:USERPROFILE '.agents\skills\video-brief'),
    [switch]$LinkCodex = $true
)
$ErrorActionPreference = 'Stop'
$repoRoot = Split-Path -Parent $PSScriptRoot

New-Item -ItemType Directory -Force -Path $TargetDir | Out-Null
New-Item -ItemType Directory -Force -Path (Join-Path $TargetDir 'scripts') | Out-Null
New-Item -ItemType Directory -Force -Path (Join-Path $TargetDir 'references') | Out-Null

# Copy core skill instructions and sanitized templates
foreach ($rel in @('SKILL.md', 'LICENSE', 'references\report-templates.md', 'references\interests.example.md')) {
    $src = Join-Path $repoRoot $rel
    if (Test-Path -LiteralPath $src) {
        Copy-Item -LiteralPath $src -Destination (Join-Path $TargetDir $rel) -Force
    }
}

# Preserve existing personal interests.md or migrate once from legacy skill folder
$localInterests = Join-Path $TargetDir 'references\interests.md'
$legacyInterests = Join-Path $LegacyDir 'references\interests.md'
if (-not (Test-Path -LiteralPath $localInterests) -and (Test-Path -LiteralPath $legacyInterests)) {
    Copy-Item -LiteralPath $legacyInterests -Destination $localInterests
    Write-Output "Migrated local personal interests.md from $legacyInterests"
}

# Sync runtime scripts (exclude repository-only verify helper)
Get-ChildItem -LiteralPath (Join-Path $repoRoot 'scripts') -File | Where-Object {
    $_.Extension -in @('.py', '.ps1') -and $_.Name -ne 'verify.py'
} | ForEach-Object {
    Copy-Item -LiteralPath $_.FullName -Destination (Join-Path $TargetDir "scripts\$($_.Name)") -Force
}

if ($LinkCodex) {
    $codexSkills = Join-Path $env:USERPROFILE '.codex\skills'
    $codexLink = Join-Path $codexSkills 'video-assistant'
    New-Item -ItemType Directory -Force -Path $codexSkills | Out-Null
    if (Test-Path -LiteralPath $codexLink) {
        $item = Get-Item -LiteralPath $codexLink -Force
        if (-not ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            throw "Refusing to overwrite non-junction directory at $codexLink"
        }
    } else {
        cmd /c mklink /J "`"$codexLink`"" "`"$TargetDir`"" | Out-Null
        if ($LASTEXITCODE -ne 0) { throw "Failed to create Codex skill junction at $codexLink" }
    }
    Write-Output "Codex link ready: $codexLink -> $TargetDir"
}

Write-Output "Synced skill to $TargetDir"
