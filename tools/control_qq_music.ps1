# Windows PowerShell 5.1 standalone SMTC transport worker (fallback / Inspect mode).
# Zero C# compilation (zero csc.exe; uses built-in WinRT projection only).
# Commands on stdin, one bounded JSON reply on stdout. EOF releases the worker if its parent exits.
param(
    [switch]$Inspect,
    [ValidateSet('all','qq','all_with_browser')][string]$SourceMode = 'all',
    [switch]$AllowBrowser
)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)

# Load built-in .NET WinRT bridge assembly only (never invokes csc.exe).
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$managerType = [Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager,Windows.Media.Control,ContentType=WindowsRuntime]
$mediaType = [Windows.Media.Control.GlobalSystemMediaTransportControlsSessionMediaProperties,Windows.Media.Control,ContentType=WindowsRuntime]
$asTask = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.IsGenericMethod -and $_.GetGenericArguments().Count -eq 1 -and
    $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
} | Select-Object -First 1
$mediaTask = $asTask.MakeGenericMethod($mediaType)

function Complete($Operation, [Type]$Type) {
    $task = $asTask.MakeGenericMethod($Type).Invoke($null, @($Operation))
    if (-not $task.Wait(3500)) { throw 'timeout' }
    return $task.Result
}

function Test-QQMusicAppId([string]$AppId) {
    if (-not $AppId) { return $false }
    return ($AppId -imatch '(?:^|[\\/!._ -])QQMusic(?:\.exe)?(?:$|[_!.\s])')
}

function Test-IgnoredMediaAppId([string]$AppId) {
    if (-not $AppId -or -not $AppId.Trim()) { return $true }
    return ($AppId -imatch '(?:^|[\\/!._ -])(WindowsAlarms|Microsoft\.WindowsAlarms|ScreenSketch|Microsoft\.Windows\.Photos|MSTeams|Teams|Zoom|WeChat|Weixin|DingTalk|Feishu|Lark|TencentMeeting|wemeet|VoovMeeting|Discord|Telegram|obs64|obs32|SystemSettings|ShellExperienceHost|LockApp|SearchApp|Cortana|StartMenuExperienceHost|chrome|GoogleChrome|chromium|msedge|MicrosoftEdge|Edge|firefox|brave|opera|OperaStable|OperaGX|vivaldi|arc|360chrome|360se|QQBrowser|SogouExplorer|quark|ucbrowser|PotPlayer|PotPlayerMini|PotPlayerMini64|vlc|mpv|bilibili|douyin|iQIYI|QyClient|QQLive|TencentVideo|Youku|Kodi|ZuneVideo|ZuneMusic|MediaPlayer|wmplayer|mpc-hc|mpc-hc64|mpc-be|mpc-be64|kmplayer)(?:\.exe)?(?:$|[_!.\s-])')
}

function Test-MusicPlayerAppId([string]$AppId) {
    if (-not $AppId -or -not $AppId.Trim()) { return $false }
    if (Test-IgnoredMediaAppId $AppId) { return $false }
    return ($AppId -imatch '(?:^|[\\/!._ -])(QQMusic|cloudmusic|NeteaseCloudMusic|163Music|KuGou|KuGouMusic|KGMusic|KwMusic|KuWo|KuWoMusic|SodaMusic|Qishui|LunaMusic|com\.luna\.music|MiguMusic|QianQian|QianQianMusic|TTPlayer|Bodian|BodianMusic|Spotify|SpotifyAB|SpotifyMusic|AppleMusic|AppleMusicWin|AppleInc\.AppleMusic|iTunes|YouTubeMusic|YouTube-Music|YouTube Music|YTMusic|ytmdesktop|AmazonMusic|Amazon\.Music|SoundCloud|Deezer|Qobuz|TIDAL|Plexamp|Roon|YesPlayMusic|lx-music|lx-music-desktop|lxmusic|luoxue|listen1|AlgerMusic|AlgerMusicPlayer|MusicFree|MusicFreeDesktop|HyPlayer|SaltPlayer|FeelUOwn|foobar2000|foobar|AIMP\d*|MusicBee|Dopamine|Strawberry|Clementine|Winamp|Cider|Feishin|Harmonoid|MediaMonkey|Audirvana)(?:\.exe)?(?:$|[_!.\s-])')
}

function Get-MediaAppPriority([string]$AppId, [bool]$AllowBrowser = $false) {
    if (-not $AppId -or -not $AppId.Trim()) { return 0 }
    if ($AppId -imatch '(?:^|[\\/!._ -])(WindowsAlarms|Microsoft\.WindowsAlarms|ScreenSketch|Microsoft\.Windows\.Photos|MSTeams|Teams|Zoom|WeChat|Weixin|DingTalk|Feishu|Lark|TencentMeeting|wemeet|VoovMeeting|Discord|Telegram|obs64|obs32|SystemSettings|ShellExperienceHost|LockApp|SearchApp|Cortana|StartMenuExperienceHost|PotPlayer|PotPlayerMini|PotPlayerMini64|vlc|mpv|douyin|iQIYI|QyClient|QQLive|TencentVideo|Youku|Kodi|ZuneVideo|ZuneMusic|MediaPlayer|wmplayer|mpc-hc|mpc-hc64|mpc-be|mpc-be64|kmplayer)(?:\.exe)?(?:$|[_!.\s-])') {
        return 0
    }
    if ($AppId -imatch '(?:^|[\\/!._ -])(QQMusic|cloudmusic|NeteaseCloudMusic|163Music|KuGou|KuGouMusic|KGMusic|KwMusic|KuWo|KuWoMusic|SodaMusic|Qishui|LunaMusic|com\.luna\.music|MiguMusic|QianQian|QianQianMusic|TTPlayer|Bodian|BodianMusic|Spotify|SpotifyAB|SpotifyMusic|AppleMusic|AppleMusicWin|AppleInc\.AppleMusic|iTunes|YouTubeMusic|YouTube-Music|YouTube Music|YTMusic|ytmdesktop|AmazonMusic|Amazon\.Music|SoundCloud|Deezer|Qobuz|TIDAL|Plexamp|Roon|YesPlayMusic|lx-music|lx-music-desktop|lxmusic|luoxue|listen1|AlgerMusic|AlgerMusicPlayer|MusicFree|MusicFreeDesktop|HyPlayer|SaltPlayer|FeelUOwn|foobar2000|foobar|AIMP\d*|MusicBee|Dopamine|Strawberry|Clementine|Winamp|Cider|Feishin|Harmonoid|MediaMonkey|Audirvana)(?:\.exe)?(?:$|[_!.\s-])') {
        if ($AllowBrowser) { return 60 }
        return 30
    }
    if ($AllowBrowser -and $AppId -imatch '(?:^|[\\/!._ -])(chrome|GoogleChrome|chromium|msedge|MicrosoftEdge|Edge|firefox|brave|opera|OperaStable|OperaGX|vivaldi|arc|360chrome|360se|QQBrowser|SogouExplorer|quark|ucbrowser|bilibili)(?:\.exe)?(?:$|[_!.\s-])') {
        return 35
    }
    return 0
}

function Select-MusicSession($AllSessions, [string]$Mode = 'all', [string]$PreferredAppId = '', [bool]$AllowBrowser = $false) {
    $statusOrder = @{
        'playing'  = 5
        'changing' = 4
        'paused'   = 3
        'stopped'  = 2
        'opened'   = 1
    }
    $browserEnabled = ($AllowBrowser -or ($Mode -eq 'all_with_browser')) -and ($Mode -ne 'qq')
    $candidates = @()
    foreach ($session in @($AllSessions)) {
        if ($null -eq $session) { continue }
        $appId = ''
        try { $appId = [string]$session.SourceAppUserModelId } catch { continue }
        if ($Mode -eq 'qq') {
            if (-not (Test-QQMusicAppId $appId)) { continue }
            $appPri = 30
        } else {
            $appPri = Get-MediaAppPriority $appId $browserEnabled
            if ($appPri -lt 30) { continue }
        }
        try {
            $info = $session.GetPlaybackInfo()
            if ($null -eq $info) { continue }
            $status = $info.PlaybackStatus.ToString().ToLowerInvariant()
        } catch { continue }
        if (-not $statusOrder.ContainsKey($status)) { continue }
        if ($Mode -ne 'qq' -and $status -in 'stopped','opened' -and $appPri -lt 20 -and $appId -ne $PreferredAppId) {
            continue
        }
        $candidates += [PSCustomObject]@{
            Session   = $session
            Info      = $info
            Status    = $status
            StatusPri = $statusOrder[$status]
            AppId     = $appId
            AppPri    = $appPri
            Preferred = [bool]($PreferredAppId -and ($appId -ieq $PreferredAppId))
        }
    }
    if ($candidates.Count -eq 0) {
        return @{ state = 'absent'; session = $null; info = $null; source_app = ''; app_pri = 0 }
    }
    $playing = @($candidates | Where-Object { $_.Status -eq 'playing' })
    if ($playing.Count -gt 0) {
        $chosen = $playing | Sort-Object -Property @{ Expression = { $_.AppPri }; Descending = $true }, @{ Expression = { if ($_.Preferred) { 1 } else { 0 } }; Descending = $true } | Select-Object -First 1
        return @{ state = $chosen.Status; session = $chosen.Session; info = $chosen.Info; source_app = $chosen.AppId; app_pri = $chosen.AppPri }
    }
    if ($PreferredAppId) {
        $kept = @($candidates | Where-Object { $_.Preferred }) | Sort-Object -Property @{ Expression = { $_.StatusPri }; Descending = $true } | Select-Object -First 1
        if ($null -ne $kept) {
            return @{ state = $kept.Status; session = $kept.Session; info = $kept.Info; source_app = $kept.AppId; app_pri = $kept.AppPri }
        }
    }
    $chosen = $candidates | Sort-Object -Property @{ Expression = { $_.StatusPri }; Descending = $true }, @{ Expression = { $_.AppPri }; Descending = $true } | Select-Object -First 1
    return @{ state = $chosen.Status; session = $chosen.Session; info = $chosen.Info; source_app = $chosen.AppId; app_pri = $chosen.AppPri }
}

function Get-TransportCaps($session) {
    $list = New-Object System.Collections.Generic.List[string]
    if ($null -eq $session) { return $list.ToArray() }
    $controls = $session.GetPlaybackInfo().Controls
    if ($controls.IsPlayEnabled) { $list.Add('play') }
    if ($controls.IsPauseEnabled) { $list.Add('pause') }
    if ($controls.IsPreviousEnabled) { $list.Add('previous') }
    if ($controls.IsNextEnabled) { $list.Add('next') }
    return $list.ToArray()
}

function Invoke-QQTransport($session, [string]$command) {
    $operation = switch ($command) {
        'play' { $session.TryPlayAsync() }
        'pause' { $session.TryPauseAsync() }
        'previous' { $session.TrySkipPreviousAsync() }
        'next' { $session.TrySkipNextAsync() }
        default { return $false }
    }
    return (Complete $operation ([bool]))
}

function Format-JsonReply([bool]$Ok, [string[]]$Caps, [string]$SourceApp, [string]$Artist = '', [string]$PlaybackType = '') {
    $capJson = if ($null -eq $Caps -or $Caps.Count -eq 0) {
        '[]'
    } else {
        '[' + (($Caps | ForEach-Object { '"' + $_ + '"' }) -join ',') + ']'
    }
    $appJson = ($SourceApp | ConvertTo-Json -Compress)
    $artistJson = ($Artist | ConvertTo-Json -Compress)
    $pbTypeJson = ($PlaybackType | ConvertTo-Json -Compress)
    $okJson = if ($Ok) { 'true' } else { 'false' }
    return "{`"ok`":$okJson,`"capabilities`":$capJson,`"volume`":null,`"source_app`":$appJson,`"artist`":$artistJson,`"playback_type`":$pbTypeJson,`"volume_delegate`":true}"
}

$manager = $null
$preferredAppId = ''
$browserAllowed = [bool]$AllowBrowser -or ($SourceMode -eq 'all_with_browser')
if ($SourceMode -eq 'all_with_browser') { $SourceMode = 'all' }

do {
    $command = if ($Inspect) { 'refresh' } else { [Console]::ReadLine() }
    if ($null -eq $command) { break }
    $command = $command.Trim()
    if ($command -cmatch '^source (all|qq|all_with_browser)$') {
        if ($Matches[1] -eq 'all_with_browser') {
            $SourceMode = 'all'
            $browserAllowed = $true
        } else {
            $SourceMode = $Matches[1]
        }
        $preferredAppId = ''
        $command = 'refresh'
    } elseif ($command -cmatch '^browser (0|1)$') {
        $browserAllowed = ($Matches[1] -eq '1')
        $preferredAppId = ''
        $command = 'refresh'
    }
    [string[]]$caps = @()
    $ok = ($command -eq 'refresh')
    $sourceApp = ''
    $artist = ''
    $playbackType = ''
    try {
        if ($null -eq $manager) { $manager = Complete ($managerType::RequestAsync()) $managerType }
        $picked = Select-MusicSession ($manager.GetSessions()) $SourceMode $preferredAppId $browserAllowed
        $session = $picked.session
        $sourceApp = [string]$picked.source_app
        if ($null -ne $session) {
            if ($picked.state -eq 'playing' -and $sourceApp) { $preferredAppId = $sourceApp }
            [string[]]$caps = @(Get-TransportCaps $session)
            if ($command -cin $caps) {
                $ok = Invoke-QQTransport $session $command
                [string[]]$caps = @(Get-TransportCaps $session)
            }
            try {
                if ($null -ne $picked.info -and $null -ne $picked.info.PlaybackType) {
                    $playbackType = ([string]$picked.info.PlaybackType).Trim().ToLowerInvariant()
                }
            } catch { }
            try {
                $mTask = $mediaTask.Invoke($null, @($session.TryGetMediaPropertiesAsync()))
                if ($mTask.Wait(80)) {
                    $props = $mTask.Result
                    if ($null -ne $props.Artist) {
                        $rawArtist = [string]$props.Artist
                        $artist = $rawArtist.Substring(0, [Math]::Min(512, $rawArtist.Length))
                    }
                    if ($null -ne $props.PlaybackType) {
                        $pt = ([string]$props.PlaybackType).Trim().ToLowerInvariant()
                        if ($pt -and $pt -ne 'unknown') {
                            $playbackType = $pt
                        } elseif (-not $playbackType) {
                            $playbackType = $pt
                        }
                    }
                }
            } catch { }
        }
    } catch { $manager = $null }

    [Console]::WriteLine((Format-JsonReply $ok $caps $sourceApp $artist $playbackType))
    [Console]::Out.Flush()
} while (-not $Inspect)
