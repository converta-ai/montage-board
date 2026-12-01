param(
    [string] $Version,
    [switch] $IncludeUpgradeFixture
)
$ErrorActionPreference = 'Stop'
Set-Location (Resolve-Path "$PSScriptRoot\..\..")

if (-not $Version) {
    $Version = (python -c 'from app import __version__; print(__version__)').Trim()
    if ($LASTEXITCODE -ne 0) { throw 'Could not read the app version.' }
}
if ($Version -notmatch '^\d+\.\d+\.\d+$') { throw 'Use an installer version in X.Y.Z format.' }

$iscc = Get-Command ISCC.exe -ErrorAction SilentlyContinue
if ($iscc) {
    $compiler = $iscc.Source
} else {
    $compiler = Join-Path ${env:ProgramFiles(x86)} 'Inno Setup 6\ISCC.exe'
    if (-not (Test-Path -LiteralPath $compiler)) { throw 'Inno Setup 6 is required on the build machine.' }
}

$build = Join-Path (Get-Location) 'build\windows'
$dist = Join-Path $build 'dist'
$output = Join-Path (Get-Location) 'artifacts\windows'
New-Item $output -ItemType Directory -Force | Out-Null
python -m PyInstaller --noconfirm --clean --distpath $dist --workpath $build packaging/windows/MontageBoard.spec
if ($LASTEXITCODE -ne 0) { throw 'PyInstaller failed.' }

function New-Installer([string] $InstallerVersion, [string] $Name) {
    & $compiler "/DAppVersion=$InstallerVersion" "/DBundle=$dist\MontageBoard" "/DOutput=$output" "/DOutputName=$Name" "$PSScriptRoot\MontageBoard.iss"
    if ($LASTEXITCODE -ne 0) { throw 'Inno Setup compilation failed.' }
}

New-Installer $Version 'MontageBoard-Setup-x64'
$installer = Join-Path $output 'MontageBoard-Setup-x64.exe'
$sha256 = (Get-FileHash -LiteralPath $installer -Algorithm SHA256).Hash.ToLowerInvariant()
[IO.File]::WriteAllText("$installer.sha256", ("$sha256  MontageBoard-Setup-x64.exe" + [char]10), [Text.Encoding]::ASCII)

if ($IncludeUpgradeFixture) {
    New-Installer '0.0.0' 'MontageBoard-Previous-x64'
}
