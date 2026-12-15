$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
& "$PSScriptRoot\start_windows.bat" @args
exit $LASTEXITCODE
