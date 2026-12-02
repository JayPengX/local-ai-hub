# Desktop shortcuts + start the tray at login.
#   powershell -ExecutionPolicy Bypass -File scripts\install-shortcuts.ps1
# "Neverending Lane" and "Local AI Chat": double-click = turn the hub on (if needed) and
# open it in the browser when ready. The tray icon then shows On/Off as usual.
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$pythonw = Join-Path $root '.venv\Scripts\pythonw.exe'
$python = Join-Path $root '.venv\Scripts\python.exe'
& $python (Join-Path $root 'scripts\make_icons.py')

$desktop = [Environment]::GetFolderPath('Desktop')
$shell = New-Object -ComObject WScript.Shell
function New-Shortcut($name, $target, $icon, $desc) {
    $lnk = $shell.CreateShortcut((Join-Path $desktop "$name.lnk"))
    $lnk.TargetPath = $pythonw
    $lnk.Arguments = "-m tray --open $target"
    $lnk.WorkingDirectory = $root
    $lnk.Description = $desc
    if (Test-Path $icon) { $lnk.IconLocation = "$icon,0" }
    $lnk.Save()
    Write-Host "  created $name on the desktop"
}
New-Shortcut 'Neverending Lane' 'neverending-lane' (Join-Path $root 'tray\icons\neverending-lane.ico') 'Turn on the local AI and open the show'
New-Shortcut 'Local AI Chat' 'chat' (Join-Path $root 'tray\icons\hub.ico') 'Turn on the local AI and open the chat'

& $python -c "from pathlib import Path; from tray import autostart; autostart.enable(Path('config.yaml').resolve()); print('  tray starts at login (Off until you use it)')"
