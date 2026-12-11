[CmdletBinding(DefaultParameterSetName='Play')]
param([Parameter(ParameterSetName='Inspect')][switch]$InspectOnly,
      [Parameter(ParameterSetName='Navigate')][switch]$NavigateOnly,
      [string]$QQMusicPath = '',
      [string]$PlaylistName = 'Miku',
      [switch]$Diagnostic)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

# Prefer environment variables passed by Python to prevent PowerShell '-' switch hijacking.
if (-not $PSBoundParameters.ContainsKey('PlaylistName') -and $env:MIKU_PLAYLIST_NAME) {
    $PlaylistName = [string]$env:MIKU_PLAYLIST_NAME
}
if (-not $PSBoundParameters.ContainsKey('QQMusicPath') -and $env:MIKU_QQ_MUSIC_PATH) {
    $QQMusicPath = [string]$env:MIKU_QQ_MUSIC_PATH
}

function Test-SafeLocalPathShape([string]$RawPath) {
    if (-not $RawPath) { return $false }
    if ($RawPath -match '[\x00\r\n]') { return $false }
    $trimmed = $RawPath.Trim().Trim('"')
    if (-not $trimmed) { return $false }
    # Reject '-' switch-like strings, UNC paths (\\server\share, //server/share), device paths (\\?\, \\.\), and file: URIs.
    if ($trimmed.StartsWith('-')) { return $false }
    if ($trimmed -match '^(\\\\|//)' -or $trimmed -imatch '^file:') { return $false }
    if ($trimmed -notmatch '^[A-Za-z]:[\\/]') { return $false }
    try {
        $uri = [Uri]$trimmed
        if ($uri.IsUnc) { return $false }
    } catch { return $false }
    return $true
}

function Test-SafeLocalExecutablePath([string]$Candidate) {
    if (-not (Test-SafeLocalPathShape $Candidate)) { return $null }
    $trimmed = $Candidate.Trim().Trim('"')
    try {
        $full = [IO.Path]::GetFullPath($trimmed)
    } catch { return $null }
    if (-not (Test-SafeLocalPathShape $full)) { return $null }
    if (-not [IO.File]::Exists($full)) { return $null }
    if ([IO.Path]::GetExtension($full) -ine '.exe') { return $null }
    if ([IO.Path]::GetFileName($full) -ine 'QQMusic.exe') { return $null }
    try {
        $item = Get-Item -LiteralPath $full -Force -ErrorAction Stop
        if ($item.PSIsContainer) { return $null }
        if ($item.LinkType -and $item.Target) {
            foreach ($target in @($item.Target)) {
                if (-not (Test-SafeLocalPathShape ([string]$target))) { return $null }
            }
        }
    } catch { return $null }
    return $full
}

function Resolve-CustomQQMusic([string]$rawPath) {
    if (-not (Test-SafeLocalPathShape $rawPath)) { return $null }
    $trimmed = $rawPath.Trim().Trim('"')
    $direct = Test-SafeLocalExecutablePath $trimmed
    if ($direct) { return $direct }
    if ([IO.Directory]::Exists($trimmed)) {
        try {
            $dirFull = [IO.Path]::GetFullPath($trimmed)
        } catch { return $null }
        if (-not (Test-SafeLocalPathShape $dirFull)) { return $null }
        $candidate = Test-SafeLocalExecutablePath (Join-Path $dirFull 'QQMusic.exe')
        if ($candidate) { return $candidate }
        foreach ($sub in (Get-ChildItem -LiteralPath $dirFull -Directory -Filter 'QQMusic*' -ErrorAction SilentlyContinue | Sort-Object LastWriteTime -Descending)) {
            $candidate = Test-SafeLocalExecutablePath (Join-Path $sub.FullName 'QQMusic.exe')
            if ($candidate) { return $candidate }
        }
    }
    return $null
}

function Find-QQMusic {
    if ($QQMusicPath -and $QQMusicPath.Trim()) {
        return (Resolve-CustomQQMusic $QQMusicPath)
    }
    $running = Get-Process -Name QQMusic -ErrorAction SilentlyContinue |
        Where-Object { $_.SessionId -eq (Get-Process -Id $PID).SessionId -and $_.Path } |
        Select-Object -First 1
    if ($running) {
        $safeRunning = Test-SafeLocalExecutablePath $running.Path
        if ($safeRunning) { return $safeRunning }
    }
    foreach ($rootKey in @('HKCU:\Software', 'HKLM:\Software', 'HKLM:\Software\WOW6432Node')) {
        $appPath = Join-Path $rootKey 'Microsoft\Windows\CurrentVersion\App Paths\QQMusic.exe'
        if (Test-Path -LiteralPath $appPath) {
            $path = ([string](Get-Item -LiteralPath $appPath).GetValue('')).Trim('"')
            $safeReg = Test-SafeLocalExecutablePath $path
            if ($safeReg) { return $safeReg }
        }
    }
    $shell = New-Object -ComObject WScript.Shell
    foreach ($folder in @([Environment]::GetFolderPath('Programs'), [Environment]::GetFolderPath('CommonPrograms'))) {
        if (-not [IO.Directory]::Exists($folder)) { continue }
        foreach ($link in (Get-ChildItem -LiteralPath $folder -Filter '*.lnk' -File -Recurse -ErrorAction SilentlyContinue)) {
            if ($link.BaseName -notmatch 'QQ\s*(音乐|Music)') { continue }
            $target = $shell.CreateShortcut($link.FullName).TargetPath
            $safeLink = Test-SafeLocalExecutablePath $target
            if ($safeLink) { return $safeLink }
        }
    }
    foreach ($base in @(${env:ProgramFiles(x86)}, $env:ProgramFiles, $env:LOCALAPPDATA)) {
        if (-not $base) { continue }
        $install = Join-Path $base 'Tencent\QQMusic'
        if (-not [IO.Directory]::Exists($install)) { continue }
        $candidate = Test-SafeLocalExecutablePath (Join-Path $install 'QQMusic.exe')
        if ($candidate) { return $candidate }
        foreach ($version in (Get-ChildItem -LiteralPath $install -Directory -Filter 'QQMusic*' | Sort-Object LastWriteTime -Descending)) {
            $candidate = Test-SafeLocalExecutablePath (Join-Path $version.FullName 'QQMusic.exe')
            if ($candidate) { return $candidate }
        }
    }
}

# Fail fast on an invalid custom QQMusicPath before compiling or launching anything.
if ($QQMusicPath -and $QQMusicPath.Trim()) {
    $validatedCustom = Resolve-CustomQQMusic $QQMusicPath
    if (-not $validatedCustom) {
        'invalid_path'
        return
    }
}

$stage = 'helper.compile'
try {
    Add-Type -AssemblyName Accessibility
    $source = [IO.File]::ReadAllText((Join-Path $PSScriptRoot 'QQPlaylistControls.cs'))
    Add-Type -TypeDefinition $source -ReferencedAssemblies 'System.dll','System.Core.dll','Accessibility.dll'
    $stage = 'window.find'
    $window = [MikuQQPlaylist]::MainWindow()
    if ($window -eq [IntPtr]::Zero -and -not $InspectOnly) {
        $stage = 'client.find'
        $client = Find-QQMusic
        if (-not $client) { 'not_installed'; return }
        $client = Test-SafeLocalExecutablePath $client
        if (-not $client) { 'invalid_path'; return }
        # The official client handles its own single-instance / tray activation.
        $stage = 'client.launch'
        Start-Process -FilePath $client -WorkingDirectory ([IO.Path]::GetDirectoryName($client))
        for ($i=0; $i -lt 36 -and $window -eq [IntPtr]::Zero; $i++) {
            Start-Sleep -Milliseconds 240
            $window = [MikuQQPlaylist]::MainWindow()
        }
    }
    if ($window -eq [IntPtr]::Zero) { 'no_window'; return }
    $stage = 'client.run'
    $cleanName = if ($PlaylistName) { ($PlaylistName -replace '[\x00\r\n]', '').Trim() } else { '' }
    $targetPlaylist = if ($cleanName) { $cleanName } else { 'Miku' }
    $status = [MikuQQPlaylist]::Run($window, [bool]$InspectOnly, [bool]$NavigateOnly, $targetPlaylist)
    if ($Diagnostic) {
        [Console]::Error.WriteLine(('stage={0} result={1} route={2}' -f [MikuQQPlaylist]::Stage,$status,[MikuQQPlaylist]::Trail))
    }
    $status
} catch {
    $exception = $_.Exception.GetBaseException()
    if ($stage -eq 'client.run' -and [MikuQQPlaylist]::Stage) { $stage = [MikuQQPlaylist]::Stage }
    $method = 'unknown'
    if ($exception.TargetSite) { $method = $exception.TargetSite.Name -replace '[^A-Za-z0-9_]','_' }
    # Keep account and track data out of diagnostics, including exception messages.
    'client_error:{0}:{1}:{2:X8}:{3}' -f $stage, $exception.GetType().Name, $exception.HResult, $method
}
