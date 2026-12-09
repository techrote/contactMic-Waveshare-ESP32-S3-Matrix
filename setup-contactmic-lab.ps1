# Offline laboratory dependencies are default; physical transports are explicit.
[CmdletBinding()]
param(
    [ValidateSet("3.11", "3.12", "3.13", "3.14")]
    [string]$PythonVersion = "3.11",
    [switch]$WithBLE,
    [switch]$WithUSB
)
Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"
$ContactMicRoot = $PSScriptRoot
$ContactMicEnvironment = Join-Path $ContactMicRoot ".contactmic-lab"
$ContactMicPython = Join-Path $ContactMicEnvironment "Scripts\python.exe"
$ContactMicExtras = @("lab")
if ($WithBLE) { $ContactMicExtras += "ble" }
if ($WithUSB) { $ContactMicExtras += "usb" }

if (-not (Test-Path $ContactMicPython)) {
    & py "-$PythonVersion" -m venv $ContactMicEnvironment
    if ($LASTEXITCODE -ne 0) { throw "Python environment creation failed. Install Python $PythonVersion with the Windows launcher." }
}
$ContactMicPackage = (Join-Path $ContactMicRoot "host") + "[" + ($ContactMicExtras -join ",") + "]"
& $ContactMicPython -m pip install --no-cache-dir $ContactMicPackage
if ($LASTEXITCODE -ne 0) { throw "Dependency installation failed; no application or device was started." }
$ContactMicReceipt = Join-Path $ContactMicEnvironment "installed-packages.txt"
& $ContactMicPython -m pip freeze --all | Set-Content -Encoding UTF8 $ContactMicReceipt
if ($LASTEXITCODE -ne 0) { throw "Unable to record installed package versions." }
& $ContactMicPython -m contactmic.lab_cli --version
if ($LASTEXITCODE -ne 0) { throw "Installed laboratory verification failed." }
Write-Host ""
Write-Host "ContactMic laboratory installed. No device was opened."
Write-Host "Run launch-contactmic-lab.cmd. Choose a labelled synthetic fixture or open a .cmlab recording."
Write-Host "Installed package receipt: $ContactMicReceipt"
Write-Host "Physical acquisition acceptance remains HOLD."
