param([switch]$AtLogin)
$ErrorActionPreference = 'Stop'
$mikuRoot = $PSScriptRoot
$mikuShell = New-Object -ComObject WScript.Shell
$mikuFolder = if ($AtLogin) { [Environment]::GetFolderPath('Startup') } else { [Environment]::GetFolderPath('Desktop') }
$mikuLink = Join-Path $mikuFolder 'Miku Desktop.lnk'
$mikuShortcut = $mikuShell.CreateShortcut($mikuLink)
function Set-MikuLoginCommand {
    $key = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run'
    $value = '"'+$mikuRuntime+'" "'+(Join-Path $mikuRoot 'main.py')+'"'
    New-ItemProperty -LiteralPath $key -Name 'Miku Desktop' -PropertyType String -Value $value -Force | Out-Null
    if ((Get-ItemPropertyValue -LiteralPath $key -Name 'Miku Desktop') -cne $value) {
        throw 'Could not verify the Miku login command.'
    }
    Write-Output 'Miku Desktop is registered in the current user startup apps.'
}
if ($AtLogin) {
    $mikuRuntime = Join-Path $mikuRoot '.venv\Scripts\pythonw.exe'
    if (-not (Test-Path -LiteralPath $mikuRuntime -PathType Leaf)) {
        throw 'Run Setup.cmd before enabling login startup.'
    }
    $startupEntries = Get-Item -LiteralPath 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run'
    if ($startupEntries.GetValueNames() -contains 'Miku Desktop') {
        Set-MikuLoginCommand
        return
    }
    $mikuShortcut.TargetPath = $mikuRuntime
    $mikuShortcut.Arguments = '"' + (Join-Path $mikuRoot 'main.py') + '"'
} else {
    $mikuShortcut.TargetPath = Join-Path $env:SystemRoot 'System32\wscript.exe'
    $mikuShortcut.Arguments = '"' + (Join-Path $mikuRoot 'Start-Miku.vbs') + '"'
}
$mikuShortcut.WorkingDirectory = $mikuRoot
$mikuShortcut.IconLocation = Join-Path $mikuRoot 'assets\miku.ico'
$mikuShortcut.Description = 'Miku Desktop Companion'
try { $mikuShortcut.Save() }
catch {
    if (-not $AtLogin) { throw }
    Set-MikuLoginCommand
    return
}
if (-not (Test-Path -LiteralPath $mikuLink -PathType Leaf)) {
    throw "The shortcut was not created: $mikuLink"
}
Write-Output $mikuLink
