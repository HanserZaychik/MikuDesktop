# Windows PowerShell 5.1 native WinRT SMTC observer & lightweight command channel.
# Zero C# compilation (zero csc.exe; uses built-in WinRT projection only).
# By default emits state names. Opt into UTF-8 track samples (-IncludeTrack) and stdin commands (-AcceptCommands).
param(
    [Parameter(Mandatory=$true)][int]$OwnerProcessId,
    [switch]$IncludeTrack,
    [switch]$IncludePeak,
    [ValidateSet('all','qq','all_with_browser')][string]$SourceMode = 'all',
    [switch]$AllowBrowser,
    [switch]$AcceptCommands
)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

# Load built-in .NET WinRT bridge assembly only (never invokes csc.exe).
Add-Type -AssemblyName System.Runtime.WindowsRuntime
if ($IncludeTrack -or $AcceptCommands) {
    [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
}

$managerType = [Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager,Windows.Media.Control,ContentType=WindowsRuntime]
$asTask = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.IsGenericMethod -and
    $_.GetGenericArguments().Count -eq 1 -and $_.GetParameters().Count -eq 1 -and
    $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
} | Select-Object -First 1
$requestManager = $asTask.MakeGenericMethod($managerType)
$mediaTask = $null
$mediaRead = @{ id=''; task=$null; started=0L }
if ($IncludeTrack) {
    $mediaType = [Windows.Media.Control.GlobalSystemMediaTransportControlsSessionMediaProperties,Windows.Media.Control,ContentType=WindowsRuntime]
    $mediaTask = $asTask.MakeGenericMethod($mediaType)
}

function Complete-WinRTOperation($Operation, [Type]$Type, [int]$TimeoutMs = 3500) {
    $task = $asTask.MakeGenericMethod($Type).Invoke($null, @($Operation))
    if (-not $task.Wait($TimeoutMs)) { throw 'timeout' }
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

function Get-TransportCaps($Session) {
    $list = New-Object System.Collections.Generic.List[string]
    if ($null -eq $Session) { return $list.ToArray() }
    $controls = $Session.GetPlaybackInfo().Controls
    if ($controls.IsPlayEnabled) { $list.Add('play') }
    if ($controls.IsPauseEnabled) { $list.Add('pause') }
    if ($controls.IsPreviousEnabled) { $list.Add('previous') }
    if ($controls.IsNextEnabled) { $list.Add('next') }
    return $list.ToArray()
}

function Invoke-MediaTransport($Session, [string]$Command) {
    $operation = switch ($Command) {
        'play'     { $Session.TryPlayAsync() }
        'pause'    { $Session.TryPauseAsync() }
        'previous' { $Session.TrySkipPreviousAsync() }
        'next'     { $Session.TrySkipNextAsync() }
        default    { return $false }
    }
    return [bool](Complete-WinRTOperation $operation ([bool]) 3500)
}

function Format-ControlReply([int]$Seq, [bool]$Ok, [string[]]$Caps, [string]$SourceApp) {
    $capJson = if ($null -eq $Caps -or $Caps.Count -eq 0) {
        '[]'
    } else {
        '[' + (($Caps | ForEach-Object { '"' + $_ + '"' }) -join ',') + ']'
    }
    $appJson = ($SourceApp | ConvertTo-Json -Compress)
    $okJson = if ($Ok) { 'true' } else { 'false' }
    return "ctrl {`"seq`":$Seq,`"ok`":$okJson,`"capabilities`":$capJson,`"source_app`":$appJson}"
}

function Get-TrackSample($Session, $Playback, $State, [string]$SourceApp) {
    $trimmedApp = if ($SourceApp.Length -gt 256) { $SourceApp.Substring(0, 256) } else { $SourceApp }
    $pbTypeFallback = ''
    try {
        if ($null -ne $Playback -and $null -ne $Playback.PlaybackType) {
            $pbTypeFallback = ([string]$Playback.PlaybackType).Trim().ToLowerInvariant()
        }
    } catch { $pbTypeFallback = '' }
    $sample = [ordered]@{
        state=$State; title=$null; artist=''; playback_type=$pbTypeFallback;
        position=$null; duration=$null; rate=0.0; source_app=$trimmedApp
    }
    if ($State -eq 'playing') {
        $sample.rate = 1.0
        if ($null -ne $Playback.PlaybackRate -and $Playback.PlaybackRate -ge 0) {
            $sample.rate = [double]$Playback.PlaybackRate
        }
    }
    try {
        $id = $Session.SourceAppUserModelId
        if ($null -eq $mediaRead.task -or $mediaRead.id -ne $id -or $clock.ElapsedMilliseconds - $mediaRead.started -gt 7500) {
            $mediaRead.id = $id
            $mediaRead.task = $mediaTask.Invoke($null, @($Session.TryGetMediaPropertiesAsync()))
            $mediaRead.started = $clock.ElapsedMilliseconds
        }
        if ($mediaRead.task.Wait(80)) {
            $props = $mediaRead.task.Result
            $title = [string]$props.Title
            $sample.title = $title.Substring(0, [Math]::Min(1024, $title.Length))
            try {
                $artist = [string]$props.Artist
                if ($null -ne $artist) {
                    $sample.artist = $artist.Substring(0, [Math]::Min(512, $artist.Length))
                }
            } catch { $sample.artist = '' }
            try {
                if ($null -ne $props.PlaybackType) {
                    $pt = ([string]$props.PlaybackType).Trim().ToLowerInvariant()
                    if ($pt -and $pt -ne 'unknown') {
                        $sample.playback_type = $pt
                    } elseif (-not $sample.playback_type) {
                        $sample.playback_type = $pt
                    }
                }
            } catch { }
            $mediaRead.task = $null
        }
    } catch { $mediaRead.task = $null }
    try {
        $timeline = $Session.GetTimelineProperties()
        $stamp = [DateTimeOffset]::UtcNow
        if ($null -ne $timeline) {
            $start = $timeline.StartTime.TotalSeconds
            $end = $timeline.EndTime.TotalSeconds
            if ($end -gt $start) { $sample.duration = $end - $start }
            $position = $timeline.Position.TotalSeconds - $start
            $updated = $timeline.LastUpdatedTime
            # WinRT's zeroed timeline is also returned by players with no position.
            if ($position -ge 0 -and ($null -ne $sample.duration -or $position -gt 0)) {
                if ($updated.Year -gt 1970) { $sample.timeline_ms = $updated.ToUnixTimeMilliseconds() }
                if ($null -ne $sample.duration) { $position = [Math]::Min($position, $sample.duration) }
                $sample.position = $position
            }
        }
        $sample.observed_ms = $stamp.ToUnixTimeMilliseconds()
    } catch { } # Keep the title and playback state if the timeline is unavailable.
    $sample | ConvertTo-Json -Compress
}

function Ensure-MediaManager {
    if ($null -eq $script:manager -or $clock.ElapsedMilliseconds - $script:openedAt -ge 60000) {
        $task = $requestManager.Invoke($null, @($managerType::RequestAsync()))
        if (-not $task.Wait(5000)) { throw 'Media manager timed out' }
        $script:manager = $task.Result
        $script:openedAt = $clock.ElapsedMilliseconds
    }
    return $script:manager
}

$owner = [Diagnostics.Process]::GetProcessById($OwnerProcessId)
$null = $owner.Handle  # Bind to this process rather than a later reuse of its PID.
$clock = [Diagnostics.Stopwatch]::StartNew()
$script:manager = $null
$script:openedAt = -60000
$last = ''
$lastApp = ''
$preferredAppId = ''
$published = -5000
$lastTrack = -5000
$stdinReader = [Console]::In
$stdinReadDelegate = if ($AcceptCommands) {
    [Delegate]::CreateDelegate([Func[string]], $stdinReader, $stdinReader.GetType().GetMethod('ReadLine'))
} else { $null }
function Start-StdinReadTask {
    if ($null -eq $stdinReadDelegate) { return $null }
    return [Threading.Tasks.Task]::Run($stdinReadDelegate)
}
$cmdTask = Start-StdinReadTask
$stopRequested = $false

$script:browserAllowed = [bool]$AllowBrowser -or ($SourceMode -eq 'all_with_browser')
if ($SourceMode -eq 'all_with_browser') { $script:SourceMode = 'all' }

function Handle-StdinCommand([string]$Line) {
    $trimmed = $Line.Trim()
    if (-not $trimmed) { return $false }
    if ($trimmed -ceq 'quit') {
        $script:stopRequested = $true
        return $true
    }
    if ($trimmed -cmatch '^source (all|qq|all_with_browser)$') {
        $modeArg = $Matches[1]
        if ($modeArg -eq 'all_with_browser') {
            $script:SourceMode = 'all'
            $script:browserAllowed = $true
        } else {
            $script:SourceMode = $modeArg
        }
        $script:preferredAppId = ''
        $mediaRead.task = $null
        $script:published = -5000
        $script:lastTrack = -5000
        return $true
    }
    if ($trimmed -cmatch '^browser (0|1)$') {
        $script:browserAllowed = ($Matches[1] -eq '1')
        $script:preferredAppId = ''
        $mediaRead.task = $null
        $script:published = -5000
        $script:lastTrack = -5000
        return $true
    }
    if ($trimmed -cmatch '^cmd (\d+) (play|pause|previous|next|refresh)$') {
        $seq = [int]$Matches[1]
        $action = $Matches[2]
        $ok = ($action -eq 'refresh')
        [string[]]$caps = @()
        $sourceApp = ''
        try {
            $mgr = Ensure-MediaManager
            $picked = Select-MusicSession ($mgr.GetSessions()) $script:SourceMode $script:preferredAppId $script:browserAllowed
            $session = $picked.session
            $sourceApp = [string]$picked.source_app
            if ($null -ne $session) {
                if ($picked.state -eq 'playing' -and $sourceApp) { $script:preferredAppId = $sourceApp }
                [string[]]$caps = @(Get-TransportCaps $session)
                if ($action -ne 'refresh' -and $action -cin $caps) {
                    $ok = Invoke-MediaTransport $session $action
                    [string[]]$caps = @(Get-TransportCaps $session)
                }
            }
        } catch {
            $script:manager = $null
            $ok = $false
            [string[]]$caps = @()
        }
        [Console]::WriteLine((Format-ControlReply $seq $ok $caps $sourceApp))
        [Console]::Out.Flush()
        return $true
    }
    return $false
}

while (-not $owner.HasExited -and -not $stopRequested) {
    if ($null -ne $cmdTask) {
        while ($cmdTask.IsCompleted -and -not $stopRequested) {
            $line = $null
            try { $line = $cmdTask.Result } catch { $stopRequested = $true; break }
            if ($null -eq $line) { $stopRequested = $true; break }
            $null = Handle-StdinCommand $line
            if (-not $stopRequested) { $cmdTask = Start-StdinReadTask }
        }
        if ($stopRequested) { break }
    }

    $selected = $null
    $sourceApp = ''
    try {
        $mgr = Ensure-MediaManager
        $selected = Select-MusicSession ($mgr.GetSessions()) $script:SourceMode $script:preferredAppId $script:browserAllowed
        $state = [string]$selected.state
        $sourceApp = [string]$selected.source_app
        if ($state -eq 'playing' -and $sourceApp) {
            $script:preferredAppId = $sourceApp
        } elseif ($state -eq 'absent') {
            $script:preferredAppId = ''
        }
    } catch {
        $state = 'unknown'
        $script:manager = $null
    }

    $changed = ($state -ne $last) -or ($sourceApp -ne $lastApp)
    $isBrowserTrack = ($IncludeTrack -and $null -ne $selected -and [int]$selected.app_pri -eq 35 -and $state -in 'playing','paused','opened' -and $null -ne $selected.session)
    if (-not $isBrowserTrack -and ($changed -or $clock.ElapsedMilliseconds - $published -ge 5000)) {
        [Console]::WriteLine($state)
        [Console]::Out.Flush()
        $published = $clock.ElapsedMilliseconds
        $last = $state
        $lastApp = $sourceApp
    }
    # Poll for in-place song changes and seeks even if Playing never changes.
    if ($IncludeTrack -and $state -in 'playing','paused','opened' -and $null -ne $selected -and $null -ne $selected.session) {
        $period = if ($state -eq 'playing') { 850 } else { 2400 }
        if ($changed -or $clock.ElapsedMilliseconds - $lastTrack -ge $period) {
            [Console]::WriteLine((Get-TrackSample $selected.session $selected.info $state $sourceApp))
            [Console]::Out.Flush()
            $lastTrack = $clock.ElapsedMilliseconds
            if ($isBrowserTrack) {
                $published = $clock.ElapsedMilliseconds
                $last = $state
                $lastApp = $sourceApp
            }
        }
    } elseif ($IncludeTrack) {
        $mediaRead.task = $null
    }

    $interval = if ($state -eq 'absent' -or $state -eq 'unknown') { 1000 } else { 300 }
    if ($null -ne $cmdTask) {
        $deadline = $clock.ElapsedMilliseconds + $interval
        while (-not $owner.HasExited -and -not $stopRequested) {
            $remaining = [int]($deadline - $clock.ElapsedMilliseconds)
            if ($remaining -le 0) { break }
            $step = [Math]::Min(250, $remaining)
            if ($cmdTask.Wait($step)) { break }
        }
    } else {
        [Threading.Thread]::Sleep($interval)
    }
}
