# Start prepare.py in the background and return at once (fits tools that time out after 60 s).
# Usage:  powershell -ExecutionPolicy Bypass -File run.ps1 -Source "<URL or file>" [-Start 3:00] [-End 8:00] [-Out DIR] [-Lang zh]
# Then poll <Out>\status.json until "done": true; logs are in <Out>\prepare.log and prepare.err.log.
param(
    [Parameter(Mandatory = $true)][string]$Source,
    [string]$Start,
    [string]$End,
    [string]$Out,
    [string]$Lang = 'zh'
)

$py = "$env:LOCALAPPDATA\Python\pythoncore-3.15-64\python.exe"
if (-not (Test-Path $py)) { $py = (& py -3.15 -c "import sys; print(sys.executable)" 2>$null) }
if (-not $py -or -not (Test-Path $py)) { Write-Error 'Python 3.15 not found'; exit 1 }

if (-not $Out) {
    if ($Source -match '^https?://') { $name = ($Source -split '\?')[0].TrimEnd('/').Split('/')[-1] }
    else { $name = [IO.Path]::GetFileNameWithoutExtension($Source) }
    $name = ($name -replace '[^\w.-]+', '_')
    if ($name.Length -gt 60) { $name = $name.Substring(0, 60) }
    $Out = Join-Path 'D:\video-test\videos' $name
}
New-Item -ItemType Directory -Force $Out | Out-Null
Remove-Item (Join-Path $Out 'status.json') -ErrorAction SilentlyContinue

# One argument string: arrays passed to Start-Process lose the inner quotes.
$script = Join-Path $PSScriptRoot 'prepare.py'
$argLine = "-X utf8 `"$script`" `"$Source`" --out `"$Out`" --lang $Lang"
if ($Start) { $argLine += " --start $Start" }
if ($End) { $argLine += " --end $End" }

$p = Start-Process -FilePath $py -ArgumentList $argLine -WindowStyle Hidden -PassThru `
    -RedirectStandardOutput (Join-Path $Out 'prepare.log') -RedirectStandardError (Join-Path $Out 'prepare.err.log')
# Keep the machine quiet and usable: half the cores, below-normal priority (child processes inherit both).
try {
    $half = [Math]::Max(2, [int]([Environment]::ProcessorCount / 2))
    $p.ProcessorAffinity = [IntPtr]([long][Math]::Pow(2, $half) - 1)
    $p.PriorityClass = 'BelowNormal'
} catch { }
Write-Output "started pid=$($p.Id)"
Write-Output "status: $(Join-Path $Out 'status.json')"
