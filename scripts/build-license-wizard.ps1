$ErrorActionPreference = "Stop"
$project = Split-Path $PSScriptRoot -Parent
Push-Location $project
try {
    & .\.venv\Scripts\python.exe -m PyInstaller --noconfirm --onefile --windowed --name LicenseWizard `
        --paths app/services --exclude-module app --exclude-module scripts `
        --distpath developer-tools --workpath tmp/lic-wizard --specpath tmp scripts/license_wizard.py
    if ($LASTEXITCODE -ne 0) { throw "LicenseWizard build failed." }
} finally {
    Pop-Location
}
