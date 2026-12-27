# Sets up the dashboard on Windows: finds your programs, asks for what it can't find, starts the dashboard, and makes
# it start whenever you sign in to Windows. Running it again does no harm. Run it in PowerShell, with your own folder:
#   powershell -ExecutionPolicy Bypass -File "C:\plex-dashboard\setup.ps1"

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$folder = $PSScriptRoot
$python = Join-Path $folder '.venv\Scripts\python.exe'

function Stop-Setup($problem, $advice) {
    Write-Host "`n$problem" -ForegroundColor Yellow
    Write-Host $advice
    exit 1
}
trap { Stop-Setup "That didn't work: $_" 'Run this script again. If it stops here once more, follow "Set it up" in README.md by hand.' }

function Invoke-Program([string[]]$command) {
    # Windows PowerShell takes anything on a program's error stream for a failure, even a mere warning.
    $ErrorActionPreference = 'Continue'
    $program, $arguments = $command
    & $program @arguments 2>&1 | ForEach-Object { "$_" }
}

function Test-Python([string[]]$command) {
    # Without Python, Windows has an empty python.exe that only points to the Microsoft Store. It never says True.
    try { (Invoke-Program ($command + '-c' + 'import sys; print(sys.version_info >= (3, 11))')) -contains 'True' } catch { $false }
}

function Get-StartupFolder { [Environment]::GetFolderPath('Startup') }

function Get-HomeAddress {
    # What other devices at home call this PC. The real network card goes before those of a VPN or a virtual machine.
    $address = try {
        Get-NetIPConfiguration | Where-Object { $_.IPv4DefaultGateway -and $_.NetAdapter.Status -ne 'Disconnected' } |
            Sort-Object { -not $_.NetAdapter.HardwareInterface } | ForEach-Object { $_.IPv4Address.IPAddress } | Select-Object -First 1
    } catch { }
    if ($address) { $address } else { $env:COMPUTERNAME }
}

function Stop-Dashboard {
    # Only the one from this folder. Its python.exe starts a second one, which does the work.
    $all = Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -match '-m\s+dashboard' }
    $mine = @($all | Where-Object { $_.ExecutablePath -eq $python }).ProcessId
    $all | Where-Object { $mine -contains $_.ProcessId -or $mine -contains $_.ParentProcessId } |
        ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
}

function Wait-Dashboard($seconds) {
    $end = (Get-Date).AddSeconds($seconds)
    do {
        Start-Sleep 1
        try { $said = (Invoke-WebRequest "http://127.0.0.1:$port/healthz" -UseBasicParsing -TimeoutSec 5).Content } catch { $said = '' }
        if ($said -eq 'ok') { return $true }
    } until ((Get-Date) -gt $end)
    $false
}

function Read-Secret($prompt) {
    while ($true) {
        $typed = [Net.NetworkCredential]::new('', (Read-Host $prompt -AsSecureString)).Password
        if ($typed -notmatch '[\x00-\x1f]') { return $typed }
        Write-Host "Ctrl+V doesn't paste here. Click the right mouse button instead."
    }
}

function ConvertTo-Setting($value) {
    if ($value -notmatch '[\s#$''"\\]') { return $value }
    $value = $value.Replace('\', '\\').Replace("'", "\'")
    if ($value.EndsWith('\')) { $value += ' ' }  # older versions of python-dotenv misread \\' and the dashboard drops the space
    "'$value'"
}

function New-Settings {
    $settings = @{}
    $questions = [ordered]@{}
    Write-Host 'Looking for your programs:'
    foreach ($name in 'Plex', 'qBittorrent', 'Ombi', 'Radarr', 'Sonarr', 'Jackett') {
        $prefix = $name.ToUpperInvariant()
        $port = $base = $null
        $problem = "I can't find it on this PC."
        try {
            if ($name -eq 'Plex') {
                $problem = "I can't find its key in this Windows account. README.md says where else to get it."
                $registry = Get-ItemProperty 'HKCU:\Software\Plex, Inc.\Plex Media Server' -ErrorAction SilentlyContinue
                if ($registry.PlexOnlineToken) { $port, $settings.PLEX_TOKEN = 32400, $registry.PlexOnlineToken }
            }
            elseif ($name -eq 'qBittorrent') {
                $web = @{ Port = 8080; Username = 'admin' }  # what it uses when the file doesn't say
                foreach ($line in Get-Content -LiteralPath (Join-Path $env:APPDATA 'qBittorrent\qBittorrent.ini') -Encoding UTF8) {
                    if ($line -match '^\[(.+)\]$') { $section = $Matches[1] }
                    # From version 5.3 on, these are in the section WebUI. Before that, they're in Preferences.
                    elseif ("$section\$line" -match '^(?:Preferences\\)?WebUI\\(.+?)=(.*)$') { $web[$Matches[1]] = $Matches[2].Trim('"') }
                }
                $problem = 'Its web page is off. Turn it on in qBittorrent, under Tools > Options > Web UI.'
                if ($web.Enabled -eq 'true') { $port, $settings.QBITTORRENT_USERNAME = $web.Port, $web.Username }
                if ($web.LocalHostAuth -ne 'false') {
                    $questions[$name] = 'QBITTORRENT_PASSWORD', "What's qBittorrent's password, for its web page and the user name $($web.Username)?"
                }
            }
            elseif ($name -eq 'Ombi') {
                $problem = "It isn't running on this PC."
                $ids = @(Get-Process Ombi -ErrorAction SilentlyContinue).Id
                $port = Get-NetTCPConnection -State Listen | Where-Object { $ids -contains $_.OwningProcess } |
                    Sort-Object LocalPort | Select-Object -First 1 -ExpandProperty LocalPort
                $questions[$name] = 'OMBI_API_KEY', "What's Ombi's key? It's in Ombi under Settings > Configuration > General, in the field Api Key."
            }
            elseif ($name -eq 'Jackett') {
                $config = Get-Content -LiteralPath (Join-Path $env:ProgramData 'Jackett\ServerConfig.json') -Raw -Encoding UTF8 | ConvertFrom-Json
                $port, $base = $config.Port, $config.BasePathOverride
                if ($config.AdminPassword) { $questions[$name] = 'JACKETT_PASSWORD', "What's Jackett's admin password?" }
            }
            else {
                $config = New-Object Xml.XmlDocument
                $config.LoadXml((Get-Content -LiteralPath (Join-Path $env:ProgramData "$name\config.xml") -Raw -Encoding UTF8))
                $port, $base, $settings["${prefix}_API_KEY"] = $config.Config.Port, $config.Config.UrlBase, $config.Config.ApiKey
            }
        }
        catch [Management.Automation.ItemNotFoundException] { }
        catch { $problem = "I can't read its settings file." }
        if ($port) { $settings["${prefix}_URL"] = ("http://127.0.0.1:$port/" + "$base".Trim('/')).TrimEnd('/') } else { $questions.Remove($name) }
        Write-Host "  ${name}: $(if ($port) { "found, on port $port" } else { "left out. $problem" })"
    }
    Write-Host 'Is one left out that you use? Press Ctrl+C, put that right and run this again. Or add it later, as README.md says.'

    Write-Host "`nChoose a password for the dashboard, with at least 10 characters. What you type stays hidden."
    do {
        $password = Read-Secret 'New password'
        $good = $password.Length -ge 10 -and $password -ceq $password.Trim() -and (Read-Secret 'Once more') -ceq $password
        if (-not $good) { Write-Host 'It needs at least 10 characters, the same both times, and no space at the start or end. Try again.' }
    } until ($good)
    $settings.DASHBOARD_PASSWORD = $password
    foreach ($name in $questions.Keys) {
        $setting, $question = $questions[$name]
        Write-Host "`n$question`nTo paste, click the right mouse button. To leave $name out, just press Enter."
        $typed = Read-Secret $name
        if ($typed.Trim()) { $settings[$setting] = $typed } else { $settings.Remove("$($name.ToUpperInvariant())_URL") }
    }

    $lines = foreach ($line in Get-Content -LiteralPath '.env.example' -Encoding UTF8) {
        if ($line -match '^(\w+)=$' -and $settings[$Matches[1]]) { $line + (ConvertTo-Setting $settings[$Matches[1]]) } else { $line }
    }
    # The dashboard asks the programs on this PC, but the links on its page have to work on other devices too.
    $address = Get-HomeAddress
    $lines += foreach ($url in @($settings.Keys) -like '*_URL' | Sort-Object) {
        $page = if ($url -eq 'PLEX_URL') { 'https://app.plex.tv/desktop' } else { $settings[$url].Replace('127.0.0.1', $address) }
        $url.Replace('_URL', '_LINK=') + $page
    }
    [IO.File]::WriteAllLines((Join-Path $folder '.env'), [string[]]$lines, [Text.UTF8Encoding]::new($false))
    Write-Host "`nYour answers are in the file .env now. It holds the keys to your programs, so keep it to yourself."
}

Set-Location -LiteralPath $folder
if (-not (Test-Path 'dashboard\config.py')) {
    Stop-Setup "The dashboard isn't in this script's folder, $folder." 'Put setup.ps1 in the folder plex-dashboard, next to README.md, and run it there.'
}
try { $null = New-Item '.venv' -ItemType Directory -Force }
catch { Stop-Setup "Windows doesn't let me write in $folder." 'Move the whole folder to C:\plex-dashboard, and run the script there.' }
$launcher = 'py -3', 'py', 'python' | Where-Object { Test-Python $_.Split(' ') } | Select-Object -First 1
if (-not $launcher) {
    Stop-Setup 'The dashboard needs Python 3.11 or newer. Install it from https://www.python.org/downloads/' 'Then open a new PowerShell window and run this script again.'
}
if (Test-Path '.env') { Write-Host 'Keeping the settings in .env. To answer the questions again, delete that file and run this script again.' }
else { New-Settings }

Write-Host "`nInstalling what the dashboard needs. This can take a few minutes."
Stop-Dashboard
if (-not (Test-Python $python)) { $said = Invoke-Program ($launcher.Split(' ') + '-m' + 'venv' + '--clear' + '.venv') }
if (Test-Python $python) { $said = Invoke-Program $python, '-m', 'pip', 'install', '--disable-pip-version-check', '-r', 'requirements.txt' }
if ($LASTEXITCODE) {
    $said | Select-Object -Last 8 | Write-Host
    Stop-Setup 'That failed. The lines above say why.' 'Check that this PC is on the internet, delete the folder .venv and run this script again.'
}

$read = "from dotenv import load_dotenv; load_dotenv('.env', interpolate=False); from dashboard.config import load; print(load().port)"
$port = @(Invoke-Program $python, '-c', $read)[-1]
if ($LASTEXITCODE) {
    Stop-Setup "There's a mistake in the file .env: $($port -replace '^.*SettingsError: ')" 'Correct it in Notepad, or delete the file. Then run this script again.'
}
$taken = Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
if ($taken) {
    Stop-Setup "Another program already uses port ${port}: $((Get-Process -Id $taken.OwningProcess).ProcessName)." `
        "Close it, or add the line DASHBOARD_PORT=$(1 + $port) to the file .env. Then run this script again."
}

$link = Join-Path (Get-StartupFolder) 'Plex dashboard.lnk'
$shortcut = (New-Object -ComObject WScript.Shell).CreateShortcut($link)
$shortcut.TargetPath = $python
$shortcut.Arguments = '-m dashboard'
$shortcut.WorkingDirectory = $folder
$shortcut.WindowStyle = 7  # minimized
$shortcut.Save()
Write-Host "`nStarting the dashboard. If Windows asks whether Python may use the network, choose Allow. It's only needed to open the"
Write-Host 'page on other devices at home.'
# Explorer starts it without administrator's rights, even if this window has them.
Start-Process explorer.exe "`"$link`""
$up = Wait-Dashboard 25
if (-not $up) {
    Stop-Dashboard
    Start-Process $link
    $up = Wait-Dashboard 40
}
if (-not $up) {
    # Its window may have closed by now, so start it once more where its words can be read.
    Stop-Dashboard
    $log = [IO.Path]::GetTempFileName()
    $null = (Start-Process $python '-m dashboard' -NoNewWindow -PassThru -RedirectStandardError $log).WaitForExit(10000)
    Stop-Dashboard
    Get-Content $log -Tail 8 | Write-Host
    Stop-Setup "The dashboard doesn't answer. The lines above are the last it said." `
        'If they name a setting, correct it in .env. If not, restart this PC. Then run this script again.'
}

try { Start-Process "http://localhost:$port/" } catch { }
Write-Host "`nDone. The dashboard is open in your browser. Sign in with the password you chose for it." -ForegroundColor Green
Write-Host "On other devices at home, open http://$(Get-HomeAddress):$port/"
Write-Host 'It runs in a window of its own. Leave that open, or minimize it. It starts again whenever you sign in to Windows.'
Write-Host "If something isn't right yet, the page says what. To type a key or password again, delete .env and run this again."
