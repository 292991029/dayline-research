param([switch]$CheckOnly)
$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$entryPoint = Join-Path $PSScriptRoot 'desktop_app.py'
$interpreters = @()
if ($env:DAYLINE_PYTHON) { $interpreters += @{ Exe = $env:DAYLINE_PYTHON; Prefix = @() } }
$interpreters += @{ Exe = (Join-Path $projectRoot '.venv\Scripts\python.exe'); Prefix = @() }
$interpreters += @{ Exe = (Join-Path $projectRoot 'runtime\python.exe'); Prefix = @() }
foreach ($name in @('py', 'python')) {
    $command = Get-Command $name -ErrorAction SilentlyContinue
    if ($command) {
        $prefix = @()
        if ($name -eq 'py') { $prefix = @('-3') }
        $interpreters += @{ Exe = $command.Source; Prefix = $prefix }
    }
}
# Compatibility with the original workstation; no longer the sole interpreter.
# BEGIN PATH-REDACTED: DAYLINE_PYTHON; see docs/PATH_REDACTION.md
# Configure the existing $env:DAYLINE_PYTHON override for your interpreter.
# END PATH-REDACTED: DAYLINE_PYTHON
$probe = "import sys,importlib.util;sys.exit(0 if sys.version_info>=(3,11) and all(importlib.util.find_spec(n) for n in ('PySide6','numpy','pandas','scipy')) else 1)"
foreach ($candidate in $interpreters) {
    if (-not (Test-Path -LiteralPath $candidate.Exe -PathType Leaf)) { continue }
    $prefixArgs = $candidate.Prefix
    try {
        & $candidate.Exe @prefixArgs -c $probe 2>$null
        if ($LASTEXITCODE -ne 0) { continue }
        if ($CheckOnly) { Write-Output $candidate.Exe; exit 0 }
        $argumentList = @($prefixArgs) + @('-B', ('"' + $entryPoint + '"'))
        # Hide the console by using pythonw/pyw, not SW_HIDE on the GUI process.
        # SW_HIDE is inherited by Qt's first window and also hides lock dialogs.
        $guiExecutable = $candidate.Exe
        $guiName = [System.IO.Path]::GetFileNameWithoutExtension($candidate.Exe) + 'w.exe'
        $guiSibling = Join-Path (Split-Path -Parent $candidate.Exe) $guiName
        if (Test-Path -LiteralPath $guiSibling -PathType Leaf) { $guiExecutable = $guiSibling }
        Start-Process -FilePath $guiExecutable -ArgumentList $argumentList -WorkingDirectory $projectRoot -WindowStyle Normal
        exit 0
    } catch { continue }
}
Add-Type -AssemblyName PresentationFramework
[System.Windows.MessageBox]::Show('No suitable Python environment found. See docs/PORTABILITY.md. Install Python 3.11+ and run: python -m pip install -e ".[desktop]"', 'Dayline Research') | Out-Null
exit 1
