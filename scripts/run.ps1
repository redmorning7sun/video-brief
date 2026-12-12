# Resolve and launch the same prepare.py invocation. Poll status.json for the returned run ID.
param(
    [Parameter(Mandatory = $true)][string]$Source,
    [string]$Start,
    [string]$End,
    [string]$Out,
    [string]$Lang = 'auto',
    [ValidateSet('auto', 'top', 'middle', 'bottom', 'full')][string]$SubtitleRegion = 'auto',
    [string]$CookiesFromBrowser,
    [string]$Proxy,
    [ValidateRange(1, 2147483647)][int]$PlaylistItem
)
$ErrorActionPreference = 'Stop'

function Join-NativeArguments([string[]]$Values) {
    # Start-Process concatenates ArgumentList. Quote once using the Windows argv rules.
    $quoted = foreach ($value in $Values) {
        '"' + (($value -replace '(\\*)"', '$1$1\"') -replace '(\\+)$', '$1$1') + '"'
    }
    return ($quoted -join ' ')
}

function Invoke-LauncherProbe([string]$Exe, [string[]]$Values) {
    $info = [Diagnostics.ProcessStartInfo]::new()
    $info.FileName = $Exe
    $info.Arguments = Join-NativeArguments $Values
    $info.UseShellExecute = $false
    $info.CreateNoWindow = $true
    $info.RedirectStandardOutput = $true
    $info.RedirectStandardError = $true
    $info.StandardOutputEncoding = [Text.Encoding]::UTF8
    $info.StandardErrorEncoding = [Text.Encoding]::UTF8
    $process = [Diagnostics.Process]::Start($info)
    try {
        $stdout = $process.StandardOutput.ReadToEndAsync()
        $stderr = $process.StandardError.ReadToEndAsync()
        if (-not $process.WaitForExit(10000)) {
            $process.Kill()
            throw "Python probe timed out after 10 seconds"
        }
        if ($process.ExitCode -ne 0) { throw $stderr.Result.Trim() }
        return $stdout.Result.Trim()
    } finally {
        $process.Dispose()
    }
}

function Find-AssistantPython {
    $candidates = @()
    if ($env:VIDEO_ASSISTANT_PYTHON) { $candidates += @{ Exe = $env:VIDEO_ASSISTANT_PYTHON } }
    if ($env:VIRTUAL_ENV) { $candidates += @{ Exe = (Join-Path $env:VIRTUAL_ENV 'Scripts\python.exe') } }
    $launcher = Get-Command py.exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($launcher) {
        foreach ($minor in 15..11) {
            $candidates += @{ Exe = $launcher.Source; Version = "-3.$minor" }
        }
    }
    if ($env:LOCALAPPDATA) {
        $candidates += @{ Exe = (Join-Path $env:LOCALAPPDATA 'Python\pythoncore-3.15-64\python.exe') }
    }
    $candidates += @{ Exe = 'python.exe' }
    foreach ($candidate in $candidates) {
        $values = @('-B', '-X', 'utf8', '-c', 'import sys; print(sys.executable) if sys.version_info >= (3, 11) else sys.exit(1)')
        if ($candidate.Version) { $values = @($candidate.Version) + $values }
        try {
            $path = Invoke-LauncherProbe $candidate.Exe $values
            if ($path -and (Test-Path -LiteralPath $path -PathType Leaf)) { return $path }
        } catch { continue }
    }
    throw 'Python 3.11+ is required. Set VIDEO_ASSISTANT_PYTHON to a working python.exe.'
}

$python = Find-AssistantPython
$values = @('-B', '-X', 'utf8', (Join-Path $PSScriptRoot 'prepare.py'), $Source,
            "--lang=$Lang", "--subtitle-region=$($SubtitleRegion.ToLowerInvariant())")
if ($Start) { $values += "--start=$Start" }
if ($End) { $values += "--end=$End" }
if ($Out) { $values += "--out=$Out" }
if ($CookiesFromBrowser) { $values += "--cookies-from-browser=$CookiesFromBrowser" }
if ($Proxy) { $values += "--proxy=$Proxy" }
if ($PlaylistItem) { $values += "--playlist-item=$PlaylistItem" }

$resolved = Invoke-LauncherProbe $python ($values + '--resolve-out')
$status = Join-Path $resolved 'status.json'
# Python opens shared logs and writes its initial status only after acquiring the directory lock.
$runId = [Guid]::NewGuid().ToString('N')
$line = Join-NativeArguments ($values + @('--background', "--run-id=$runId"))
$p = Start-Process -FilePath $python -ArgumentList $line -WindowStyle Hidden -PassThru
try {
    $half = [Math]::Max(2, [int]([Environment]::ProcessorCount / 2))
    $p.ProcessorAffinity = [IntPtr]([long][Math]::Pow(2, $half) - 1)
    $p.PriorityClass = 'BelowNormal'
} catch { }

# Do not present a previous run's success as this launch's result.
$deadline = [DateTime]::UtcNow.AddSeconds(10)
do {
    try {
        $state = Get-Content -LiteralPath $status -Raw -Encoding UTF8 | ConvertFrom-Json
        if ($state.run_id -eq $runId) {
            Write-Output "started pid=$($state.pid) run_id=$($state.run_id)"
            Write-Output "status: $status"
            return
        }
    } catch { }
    if ($p.HasExited) { throw "Failed to acquire or initialize output directory: $resolved" }
    Start-Sleep -Milliseconds 100
} while ([DateTime]::UtcNow -lt $deadline)
throw "No initial status after 10 seconds. Check PID $($p.Id) and $status"
