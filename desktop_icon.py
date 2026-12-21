"""Keep the Windows "URTO" / "URTO Updater" shortcuts on the current logo.

The shortcuts made by the two "Create ... Desktop Icon.vbs" scripts point at
an .ico file inside this folder. When the logo changes, Windows keeps showing
the old picture from its icon cache as long as the shortcut points at the same
file path, so this points every URTO shortcut at the logo's own file name
(LOGO_ICO below), which Windows has never cached. Runs on the desktop app's
startup in the background, does nothing anywhere but Windows, and only once
per logo (remembered in DATA_DIR/desktop_icon.txt). When the logo changes
again, ship it under a NEW .ico file name and change LOGO_ICO.

Shortcuts are found on the Desktop (yours and the shared one, including a
OneDrive Desktop), in the Start menu and in taskbar pins, and only ones that
open THIS folder's launch_desktop.pyw or urto_updater.pyw are touched.
"""
import base64
import os
import subprocess
from pathlib import Path

INSTALL_DIR = Path(__file__).resolve().parent
LOGO_ICO = "urto_logo.ico"
MARKER_NAME = "desktop_icon.txt"

_PS_SCRIPT = r"""
$ErrorActionPreference = 'SilentlyContinue'
$ws = New-Object -ComObject WScript.Shell
$ico = $env:URTO_ICON
$targets = @($env:URTO_LAUNCHER.ToLower(), $env:URTO_UPDATER.ToLower())
$want = "$ico,0"
$dirs = @(
  @([Environment]::GetFolderPath('Desktop'), $false),
  @([Environment]::GetFolderPath('CommonDesktopDirectory'), $false),
  @((Join-Path $env:USERPROFILE 'Desktop'), $false),
  @((Join-Path $env:USERPROFILE 'OneDrive\Desktop'), $false),
  @([Environment]::GetFolderPath('Programs'), $true),
  @([Environment]::GetFolderPath('CommonPrograms'), $true),
  @((Join-Path $env:APPDATA 'Microsoft\Internet Explorer\Quick Launch\User Pinned\TaskBar'), $false)
)
$seen = @{}
$found = 0; $changed = 0
foreach ($d in $dirs) {
  $path = $d[0]
  if (-not $path -or -not (Test-Path -LiteralPath $path)) { continue }
  $items = if ($d[1]) { Get-ChildItem -LiteralPath $path -Filter *.lnk -Recurse -File } else { Get-ChildItem -LiteralPath $path -Filter *.lnk -File }
  foreach ($f in $items) {
    $key = $f.FullName.ToLower()
    if ($seen.ContainsKey($key)) { continue }
    $seen[$key] = 1
    try { $s = $ws.CreateShortcut($f.FullName) } catch { continue }
    $t = ($s.TargetPath + ' ' + $s.Arguments).ToLower()
    $hit = $false
    foreach ($x in $targets) { if ($x -and $t.Contains($x)) { $hit = $true } }
    if (-not $hit) { continue }
    $found++
    if ($s.IconLocation -ne $want) {
      try { $s.IconLocation = $want; $s.Save(); $changed++ } catch { }
    }
  }
}
Write-Output "found=$found changed=$changed"
"""


def _marker_path():
    try:
        import crm
        return Path(crm.DATA_DIR) / MARKER_NAME
    except Exception:
        return None


def refresh_shortcut_icons(force=False):
    """Point this folder's URTO shortcuts at the current logo. Returns a short
    status string (for logs/tests); never raises."""
    if os.name != "nt":
        return "skipped: not Windows"
    ico = INSTALL_DIR / "static" / LOGO_ICO
    if not ico.exists():
        return "skipped: logo file missing"
    marker = _marker_path()
    if not force and marker and marker.exists():
        try:
            if marker.read_text(encoding="utf-8").strip() == f"{LOGO_ICO}|{INSTALL_DIR}":
                return "skipped: already done"
        except OSError:
            pass
    env = dict(os.environ)
    env["URTO_ICON"] = str(ico)
    env["URTO_LAUNCHER"] = str(INSTALL_DIR / "launch_desktop.pyw")
    env["URTO_UPDATER"] = str(INSTALL_DIR / "urto_updater.pyw")
    encoded = base64.b64encode(_PS_SCRIPT.encode("utf-16-le")).decode("ascii")
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
             "-EncodedCommand", encoded],
            env=env, capture_output=True, text=True, timeout=60,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).stdout.strip()
    except Exception as e:
        return f"failed: {e}"
    found = changed = 0
    for part in out.split():
        if part.startswith("found="):
            found = int(part[6:] or 0)
        elif part.startswith("changed="):
            changed = int(part[8:] or 0)
    if changed:
        _tell_explorer()
    # Remember it only once at least one shortcut was found, so a shortcut
    # made later (or a desktop that wasn't reachable) gets another try.
    if found and marker:
        try:
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.write_text(f"{LOGO_ICO}|{INSTALL_DIR}", encoding="utf-8")
        except OSError:
            pass
    return f"found={found} changed={changed}"


def _tell_explorer():
    """Ask Windows to redraw icons now instead of at the next sign-in."""
    try:
        import ctypes
        SHCNE_ASSOCCHANGED, SHCNF_IDLIST, SHCNF_FLUSH = 0x08000000, 0x0000, 0x1000
        ctypes.windll.shell32.SHChangeNotify(SHCNE_ASSOCCHANGED, SHCNF_IDLIST | SHCNF_FLUSH, None, None)
    except Exception:
        pass
    try:
        subprocess.run(["ie4uinit.exe", "-show"], timeout=20, capture_output=True,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except Exception:
        pass
