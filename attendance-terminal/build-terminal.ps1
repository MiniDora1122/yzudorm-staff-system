# Copyright (c) 2026 Tay Yang Long. All Rights Reserved. Designed & Developed by Tay Yang Long.
param([switch]$Clean)

$ErrorActionPreference = "Stop"
$root = $PSScriptRoot
$output = Join-Path $root "DormAttendanceTerminal.exe"
$kiosk = Join-Path $root "DormAttendanceKiosk.exe"
$projectRoot = Split-Path $root -Parent
$builderPython = Join-Path $projectRoot ".venv\Scripts\python.exe"
$compiler = Join-Path $env:WINDIR "Microsoft.NET\Framework64\v4.0.30319\csc.exe"
if (-not (Test-Path -LiteralPath $compiler)) { throw ".NET Framework C# compiler not found: $compiler" }
$runningKiosk = Get-Process -Name "DormAttendanceKiosk" -ErrorAction SilentlyContinue |
    Where-Object { $_.Path -eq $kiosk }
if ($runningKiosk) {
    $processIds = ($runningKiosk.Id -join ", ")
    throw "DormAttendanceKiosk.exe is running (PID: $processIds). Close the attendance kiosk before rebuilding it."
}
if ($Clean -and (Test-Path -LiteralPath $output)) { Remove-Item -LiteralPath $output }
if ($Clean -and (Test-Path -LiteralPath $kiosk)) { Remove-Item -LiteralPath $kiosk }
if (-not (Test-Path -LiteralPath $builderPython)) { throw "Development Python environment not found: $builderPython" }
$tlsPolicyPath = & $builderPython -c "from pathlib import Path; import ssl; print(Path(ssl.__file__).with_name('codex-rejected-cas.pem'))"
$sslData = @()
if ($tlsPolicyPath -and (Test-Path -LiteralPath $tlsPolicyPath -PathType Leaf)) {
    $sslData = @("--add-data", ("${tlsPolicyPath}:."))
}
& $builderPython -m PyInstaller --noconfirm --clean --onefile --windowed `
    --name DormAttendanceKiosk --distpath $root --workpath (Join-Path $root ".build\work") `
    --specpath (Join-Path $root ".build") @sslData (Join-Path $root "attendance_terminal.py")
if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $kiosk)) { throw "Attendance kiosk compilation failed." }
& $compiler /nologo /target:winexe /optimize+ /platform:anycpu `
    /reference:System.dll /reference:System.Core.dll /reference:System.Drawing.dll /reference:System.Windows.Forms.dll `
    /out:"$output" (Join-Path $root "DormAttendanceTerminal.cs")
if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $output)) { throw "Terminal launcher compilation failed." }
Write-Output "Built: $output"
Write-Output "Built: $kiosk"
