param(
    [switch]$Setup,
    [switch]$Offline,
    [switch]$WithModel,
    [switch]$SetupTeam,
    [switch]$WithTeam,
    [int]$Port = 8770,
    [string]$DataDir
)
$ErrorActionPreference = 'Stop'
$AppDir = $PSScriptRoot
# Python 3.11 on Windows can ignore UTF-8 editable-install .pth entries
# beneath a non-ASCII directory. Always launch this checkout's bundled source.
$AppSource = Join-Path $AppDir 'src'
if ($env:PYTHONPATH) { $env:PYTHONPATH = $AppSource + [IO.Path]::PathSeparator + $env:PYTHONPATH }
else { $env:PYTHONPATH = $AppSource }
if (-not $DataDir) { $DataDir = Join-Path $AppDir '.scitrace-langchain' }
elseif (-not [IO.Path]::IsPathRooted($DataDir)) { $DataDir = Join-Path $AppDir $DataDir }
if ($SetupTeam) { $Setup = $true }
$LocalPython = Join-Path $AppDir '.venv\Scripts\python.exe'
if ($Setup) {
    if (-not (Test-Path -LiteralPath $LocalPython)) {
        & python -m venv (Join-Path $AppDir '.venv')
        if ($LASTEXITCODE -ne 0) { throw 'Python 3.11+ is required to create the environment.' }
    }
    & $LocalPython -m pip install -r (Join-Path $AppDir 'requirements-lock.txt')
    if ($LASTEXITCODE -ne 0) { throw 'Pinned dependency installation failed.' }
    & $LocalPython -m pip install --no-deps -e "$AppDir[test]"
    if ($LASTEXITCODE -ne 0) { throw 'Dependency installation failed. Check your network and pip configuration.' }
}
if (-not (Test-Path -LiteralPath $LocalPython)) {
    throw 'Run .\start.ps1 -Setup once to install the application.'
}
if ($Offline) {
    $env:API_KEY = ''
    $env:DEEPSEEK_API_KEY = ''
}
if (-not $Offline -and ($WithModel -or $WithTeam -or $env:API_KEY -or $env:DEEPSEEK_API_KEY)) {
    if (-not $env:API_BASE) { $env:API_BASE = 'https://api.deepseek.com' }
    if ($env:API_BASE.TrimEnd('/') -ceq 'https://api.deepseek.com') {
        if (-not $env:MODEL_NAME) { $env:MODEL_NAME = 'deepseek-v4-flash' }
        if (-not $env:API_KEY) { $env:API_KEY = $env:DEEPSEEK_API_KEY }
    }
    elseif (-not $env:MODEL_NAME) { throw 'Set MODEL_NAME explicitly for a custom API_BASE.' }
    if (-not $env:API_KEY) {
        $SecretInput = Read-Host 'API_KEY (hidden; used only in this process)' -AsSecureString
        $SecretPointer = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($SecretInput)
        try { $env:API_KEY = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($SecretPointer) }
        finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($SecretPointer) }
    }
    if (-not $env:MODEL_NAME -or -not $env:API_KEY) { throw 'MODEL_NAME and API_KEY cannot be empty.' }
}
$env:LANGSMITH_TRACING = 'false'
$env:LANGCHAIN_TRACING_V2 = 'false'
Write-Host "SciTrace LangChain: http://127.0.0.1:$Port"
& $LocalPython -m scitrace_langchain --data-dir $DataDir serve --port $Port
exit $LASTEXITCODE
