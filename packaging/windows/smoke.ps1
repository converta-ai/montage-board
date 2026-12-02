param(
    [Parameter(Mandatory = $true)] [string] $Setup,
    [string] $PreviousSetup,
    [Parameter(Mandatory = $true)] [string] $Results
)
$ErrorActionPreference = 'Stop'
$Setup = (Resolve-Path -LiteralPath $Setup).Path
if ($PreviousSetup) { $PreviousSetup = (Resolve-Path -LiteralPath $PreviousSetup).Path }

$expected = ((Get-Content -LiteralPath "$Setup.sha256" -Raw).Trim() -split '\s+')[0]
$actual = (Get-FileHash -LiteralPath $Setup -Algorithm SHA256).Hash
if ($expected -notmatch '^[a-fA-F0-9]{64}$' -or $actual -ne $expected) { throw 'Installer SHA-256 mismatch.' }

$installed = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\{366D3DDC-D314-491B-91A2-0D47F57B39D8}_is1'
if (Test-Path $installed) { throw 'Use this smoke test in a clean Windows profile.' }
$startup = Join-Path ([Environment]::GetFolderPath('Startup')) 'Montage Board.lnk'
$desktop = Join-Path ([Environment]::GetFolderPath('DesktopDirectory')) 'Montage Board.lnk'
$startMenu = Join-Path ([Environment]::GetFolderPath('Programs')) 'Montage Board\Montage Board.lnk'
if ((Test-Path $startup) -or (Test-Path $desktop) -or (Test-Path $startMenu)) {
    throw 'Existing Montage Board shortcuts found. Use a clean Windows profile.'
}

New-Item $Results -ItemType Directory -Force | Out-Null
$Results = (Resolve-Path -LiteralPath $Results).Path
$work = Join-Path $env:TEMP ("MontageBoardSmoke-" + [guid]::NewGuid().ToString('N'))
$program = Join-Path $work 'Installed program'
$projects = Join-Path $work ('Projects ' + [char]0x0416)
$sourceAppData = $env:APPDATA
$sourceLocalPort = $env:LOCAL_PORT
$sourcePythonUtf8 = $env:PYTHONUTF8
$env:APPDATA = Join-Path $work 'Roaming'
$env:LOCAL_PORT = '18765'
$env:PYTHONUTF8 = '0'
$profilePath = Join-Path $env:APPDATA 'Montage Board'
$exe = Join-Path $program 'MontageBoard.exe'
$url = 'http://127.0.0.1:18765'
$providerPort = 18768
$session = New-Object Microsoft.PowerShell.Commands.WebRequestSession
$mock = $null
$status = 'FAIL'

function Run-Installer($Path, $Tasks, $Phase) {
    $log = Join-Path $Results "$Phase.log"
    $argument = @('/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART',
                  ('/DIR="' + $program + '"'), ("/TASKS=" + $Tasks), ('/LOG="' + $log + '"'))
    $process = Start-Process -FilePath $Path -ArgumentList $argument -Wait -PassThru
    if ($process.ExitCode -ne 0) { throw "$Phase exited with $($process.ExitCode)." }
}

# The board tab in a browser: session cookie, the service header, and its own Origin on
# state-changing requests (browsers do not send Origin on same-origin GET).
# Windows PowerShell keeps -Headers inside -WebSession and resends them on every later
# request, so the session headers are cleared first: one probe must not leak into the next.
function Invoke-Board($Path, $Method = 'GET', $Body = $null, $Headers = @{}) {
    $session.Headers.Clear()
    $baseHeaders = @{'X-Requested-With' = 'montage-board'}
    if ($Method -ne 'GET' -and $Method -ne 'HEAD') { $baseHeaders['Origin'] = $url }
    foreach ($name in $Headers.Keys) { $baseHeaders[$name] = $Headers[$name] }
    $options = @{Uri = "$url$Path"; Method = $Method; Headers = $baseHeaders;
                 WebSession = $session; TimeoutSec = 5; UseBasicParsing = $true}
    if ($null -ne $Body) {
        $json = ConvertTo-Json -InputObject $Body -Depth 12 -Compress
        $options.Body = [Text.Encoding]::UTF8.GetBytes($json)
        $options.ContentType = 'application/json; charset=utf-8'
    }
    Invoke-WebRequest @options
}

function Invoke-BoardJson($Path, $Method = 'GET', $Body = $null, $Headers = @{}) {
    $response = Invoke-Board $Path $Method $Body $Headers
    [Text.Encoding]::UTF8.GetString($response.RawContentStream.ToArray()) | ConvertFrom-Json
}

function Start-Board {
    Start-Process -FilePath $exe -ArgumentList '--background' | Out-Null
    $until = [DateTime]::UtcNow.AddSeconds(35)
    do {
        try {
            $health = Invoke-BoardJson '/api/health'
            if ($health.status -eq 'ok' -and $health.app -eq 'montage-board') { return }
        } catch { Start-Sleep -Milliseconds 250 }
    } while ([DateTime]::UtcNow -lt $until)
    throw 'Installed Montage Board did not start.'
}

# The board stores the projects folder resolved (Path.resolve), so it may differ from the
# path given in text: on GitHub runners TEMP is the 8.3 short name C:\Users\RUNNER~1\...
# Two paths name the same folder if a marker created through one is visible through the other.
function Test-SameFolder($A, $B) {
    if (-not $A -or -not $B -or -not (Test-Path -LiteralPath $A -PathType Container)) { return $false }
    $name = 'same-folder-' + [guid]::NewGuid().ToString('N')
    $marker = Join-Path $A $name
    New-Item -ItemType File -Path $marker | Out-Null
    try { return (Test-Path -LiteralPath (Join-Path $B $name)) } finally { Remove-Item -LiteralPath $marker -Force }
}

# An agent or a script: API key only, no cookie and no browser headers.
function Invoke-AgentJson($Path, $Key, $Headers = @{}) {
    $all = @{Authorization = "Bearer $Key"}
    foreach ($name in $Headers.Keys) { $all[$name] = $Headers[$name] }
    $response = Invoke-WebRequest -Uri "$url$Path" -Headers $all -TimeoutSec 5 -UseBasicParsing
    [Text.Encoding]::UTF8.GetString($response.RawContentStream.ToArray()) | ConvertFrom-Json
}

# A request the board must refuse, sent with exactly the given headers through a throwaway
# session that shares only the cookies of the board tab.
function Expect-Forbidden($Path, $Method, $Headers) {
    $probe = New-Object Microsoft.PowerShell.Commands.WebRequestSession
    $probe.Cookies = $session.Cookies
    $options = @{Uri = "$url$Path"; Method = $Method; Headers = $Headers; WebSession = $probe;
                 TimeoutSec = 5; UseBasicParsing = $true}
    if ($Method -ne 'GET') { $options.Body = [byte[]]@(123, 125); $options.ContentType = 'application/json' }
    try {
        Invoke-WebRequest @options | Out-Null
    } catch {
        if ($_.Exception.Response -and [int]$_.Exception.Response.StatusCode -eq 403) { return }
        throw
    }
    throw "Cross-site $Method $Path was not blocked."
}

try {
    foreach ($port in ([int]$env:LOCAL_PORT), $providerPort) {
        $listener = [Net.Sockets.TcpListener]::new([Net.IPAddress]::Loopback, $port)
        try { $listener.Start() } finally { $listener.Stop() }
    }

    $mock = Start-Job -ArgumentList $providerPort -ScriptBlock {
        param($Port)
        $listener = [Net.Sockets.TcpListener]::new([Net.IPAddress]::Loopback, $Port)
        $listener.Start()
        try {
            while ($true) {
                $sock = $listener.AcceptTcpClient()
                try {
                    $sock.ReceiveTimeout = 4000
                    $stream = $sock.GetStream()
                    $reader = [IO.StreamReader]::new($stream)
                    $line = $reader.ReadLine()
                    $authorized = $false
                    while ($header = $reader.ReadLine()) {
                        if ($header -eq 'Authorization: Bearer sandbox-provider-secret') { $authorized = $true }
                    }
                    $body = '{"data":[{"id":"sandbox-text"},{"id":"sandbox-image"}]}'
                    $status = '200 OK'
                    if ($line -notmatch '^GET /v1/models HTTP/' -or -not $authorized) {
                        $body = '{"error":{"message":"Unexpected request"}}'
                        $status = '400 Bad Request'
                    }
                    $crlf = [string][char]13 + [char]10
                    $lines = @("HTTP/1.1 $status", "Content-Length: $($body.Length)",
                               'Content-Type: application/json', 'Connection: close', '', $body)
                    $bytes = [Text.Encoding]::ASCII.GetBytes(($lines -join $crlf))
                    $stream.Write($bytes, 0, $bytes.Length)
                } finally { $sock.Dispose() }
            }
        } finally { $listener.Stop() }
    }
    $mockReady = $false
    for ($i = 0; $i -lt 30; $i++) {
        try {
            $probe = Invoke-WebRequest "http://127.0.0.1:$providerPort/v1/models" -UseBasicParsing -TimeoutSec 1 -Headers @{
                Authorization = 'Bearer sandbox-provider-secret'
            }
            $mockReady = $probe.StatusCode -eq 200
            if ($mockReady) { break }
        } catch { Start-Sleep -Milliseconds 200 }
    }
    if (-not $mockReady) { throw 'Local provider stub could not start.' }

    $first = if ($PreviousSetup) { $PreviousSetup } else { $Setup }
    Run-Installer $first '' '01-install'
    if (!(Test-Path $startMenu) -or (Test-Path $startup)) { throw 'Unexpected first-install shortcuts.' }
    Start-Board
    $sockets = @(Get-NetTCPConnection -LocalPort ([int]$env:LOCAL_PORT) -State Listen)
    if (!$sockets.Count -or @($sockets | Where-Object { $_.LocalAddress -ne '127.0.0.1' }).Count) {
        throw 'Desktop server is not restricted to IPv4 loopback.'
    }
    $wizard = Invoke-Board '/'
    if ($wizard.BaseResponse.ResponseUri.AbsolutePath -ne '/setup') { throw 'First run did not open the setup wizard.' }
    Invoke-Board '/static/js/setup.js' | Out-Null
    Expect-Forbidden '/api/projects' 'GET' @{Origin = 'https://foreign.invalid'}
    Expect-Forbidden '/api/setup' 'POST' @{'Sec-Fetch-Site' = 'same-site'; 'X-Requested-With' = 'montage-board'}
    # Cookie of the board tab, but no Origin: not the board tab.
    Expect-Forbidden '/api/setup/check' 'POST' @{'X-Requested-With' = 'montage-board'}

    $provider = @{url = "http://127.0.0.1:$providerPort/v1"; key = 'sandbox-provider-secret'}
    $check = Invoke-BoardJson '/api/setup/check' 'POST' $provider
    if (!$check.reachable -or 'sandbox-text' -notin $check.models) { throw 'Provider check did not list models.' }
    Invoke-Board '/api/setup' 'POST' @{
        projects = $projects; provider = $provider; mode = 'advanced';
        models = @{prompt = 'sandbox-text'; image = 'sandbox-image'}
    } | Out-Null
    $projectFolder = 'Example-' + [char]0x0416
    $project = Invoke-BoardJson '/api/projects' 'POST' @{
        name = 'Windows installer smoke test'; folder = $projectFolder
    }
    $info = Invoke-BoardJson '/api/system/info'
    if ($projectFolder -notin $info.project_folders) { throw 'Cyrillic project folder was not listed.' }
    Invoke-Board "/api/projects/$($project.id)/shots" 'POST' @{shots = @(@{code = 'T01'; prompt_first = 'Test prompt'})} | Out-Null
    $agent = Invoke-BoardJson '/api/settings/agents' 'POST' @{name = 'windows-smoke'; role = 'read'}
    $markers = @($provider.key, $agent.key)
    foreach ($secretFile in @('session.dpapi', 'setup.dpapi', 'agents.dpapi')) {
        if (!(Test-Path (Join-Path $profilePath $secretFile))) { throw "Missing $secretFile." }
    }
    foreach ($file in (Get-ChildItem -LiteralPath $profilePath -Recurse -File)) {
        $share = [IO.FileShare]::ReadWrite -bor [IO.FileShare]::Delete
        $stream = [IO.File]::Open($file.FullName, [IO.FileMode]::Open, [IO.FileAccess]::Read, $share)
        $reader = [IO.StreamReader]::new($stream, [Text.Encoding]::UTF8)
        try { $contents = $reader.ReadToEnd() } finally { $reader.Dispose() }
        foreach ($marker in $markers) {
            if ($contents.Contains($marker)) { throw "Plaintext secret found in $($file.Name)." }
        }
    }

    # The first version is running when the updater starts.
    Run-Installer $Setup 'autostart,desktopicon' '02-upgrade'
    if (!(Test-Path $startup) -or !(Test-Path $desktop)) { throw 'Selected shortcuts are missing after upgrade.' }
    $shell = New-Object -ComObject WScript.Shell
    if ($shell.CreateShortcut($startup).Arguments -ne '--background') { throw 'Autostart would open the browser.' }
    Start-Board
    $appLog = Join-Path $profilePath 'logs\montage.log'
    if ((Get-Content -LiteralPath $appLog -Encoding UTF8) -notcontains 'Python UTF-8 mode: 1') {
        throw 'The packaged interpreter did not enable UTF-8 mode.'
    }
    $setupInfo = Invoke-BoardJson '/api/setup'
    if (!$setupInfo.complete) { throw 'Desktop settings did not survive upgrade: setup is not complete.' }
    if (!$setupInfo.provider_configured) { throw 'Desktop settings did not survive upgrade: provider is missing.' }
    if (-not (Test-SameFolder $projects $setupInfo.projects)) {
        throw "Desktop settings did not survive upgrade: projects folder '$($setupInfo.projects)' is not '$projects'."
    }
    $routing = Invoke-BoardJson '/api/settings/ai'
    if ($routing.active.prompt.model -ne 'sandbox-text' -or $routing.active.image.model -ne 'sandbox-image') {
        throw 'Model routes did not survive upgrade.'
    }
    $after = Invoke-BoardJson "/api/projects/$($project.id)/shots"
    if (@($after.items).Count -ne 1 -or $after.items[0].code -ne 'T01') { throw 'Project data did not survive upgrade.' }
    $identity = Invoke-AgentJson '/api/whoami' $agent.key
    if ($identity.role -ne 'read') { throw 'DPAPI agent key did not survive upgrade.' }
    # Agents and scripts authenticate by key, so a foreign Origin must not stop them.
    $foreign = Invoke-AgentJson '/api/whoami' $agent.key @{Origin = 'https://foreign.invalid'}
    if ($foreign.kind -ne 'agent') { throw 'Agent request with a key was blocked by the Origin check.' }
    $providerCheck = Invoke-BoardJson '/api/settings/ai/providers/desktop/check' 'POST'
    if (!$providerCheck.reachable) { throw 'DPAPI provider key did not survive upgrade.' }

    Run-Installer $Setup '' '03-disable-autostart'
    if (Test-Path $startup) { throw 'Autostart shortcut remained after deselecting it.' }
    $uninstaller = Get-ChildItem -LiteralPath $program -Filter 'unins*.exe' | Select-Object -First 1
    $uninstall = Start-Process -FilePath $uninstaller.FullName -ArgumentList '/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART' -Wait -PassThru
    if ($uninstall.ExitCode -ne 0 -or (Test-Path $exe) -or (Test-Path $startMenu)) { throw 'Uninstall failed.' }
    if (!(Test-Path (Join-Path $profilePath 'data\montage.db')) -or !(Test-Path (Join-Path $projects $projectFolder))) {
        throw 'Uninstall removed the data or projects.'
    }
    $status = 'PASS'
} catch {
    $_ | Out-String | Set-Content -LiteralPath (Join-Path $Results 'error.txt') -Encoding UTF8
    throw
} finally {
    if (Test-Path $exe) {
        Start-Process -FilePath $exe -ArgumentList '--stop' -Wait | Out-Null
    }
    if ($mock) { Remove-Job -Job $mock -Force }
    $env:APPDATA = $sourceAppData
    $env:LOCAL_PORT = $sourceLocalPort
    $env:PYTHONUTF8 = $sourcePythonUtf8
    $logPath = Join-Path $profilePath 'logs\montage.log'
    if (Test-Path $logPath) { Copy-Item $logPath (Join-Path $Results 'montage.log') -Force }
    ("$status " + [DateTime]::UtcNow.ToString('o')) |
        Set-Content -LiteralPath (Join-Path $Results 'result.txt') -Encoding ascii
}
