# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Copyright (c) 2026 walidriachy (https://github.com/walidriachy/tidydrop)
"""Windows installer and uninstaller, built into the app itself.

Double-clicking "TidyDrop Setup.exe" shows a small Install window.
It installs for the current user only (no administrator password):
  - the app     -> %LOCALAPPDATA%\\Programs\\TidyDrop\\TidyDrop.exe
  - Start menu shortcut (and optionally a desktop shortcut)
  - "Start at login" (optional)
  - an entry in Settings > Apps > Installed apps, with Uninstall
Running a newer Setup updates the installed copy in place.
"""
from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import APP_NAME, __version__, autostart
from .paths import INSTANCE_PORT, NO_WINDOW, app_data_dir, same_path

INSTALL_DIR = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "Programs" / APP_NAME
INSTALLED_EXE = INSTALL_DIR / f"{APP_NAME}.exe"
UNINSTALL_KEY = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\TidyDrop"
CSIDL_PROGRAMS = 0x02            # Start menu > Programs (this user)
CSIDL_DESKTOPDIRECTORY = 0x10    # Desktop (follows OneDrive redirection)
DETACHED = 0x00000008            # DETACHED_PROCESS


def _special_folder(csidl: int) -> Path:
    import ctypes

    buffer = ctypes.create_unicode_buffer(260)
    ctypes.windll.shell32.SHGetFolderPathW(None, csidl, None, 0, buffer)
    return Path(buffer.value)


def shortcut_paths() -> list[Path]:
    return [
        _special_folder(CSIDL_PROGRAMS) / f"{APP_NAME}.lnk",
        _special_folder(CSIDL_DESKTOPDIRECTORY) / f"{APP_NAME}.lnk",
    ]


def running_installed_copy() -> bool:
    return same_path(sys.executable, INSTALLED_EXE)


def _make_shortcut(link: Path, target: Path) -> None:
    script = (
        "$s=(New-Object -ComObject WScript.Shell).CreateShortcut($env:DO_LINK);"
        "$s.TargetPath=$env:DO_TARGET;$s.WorkingDirectory=$env:DO_DIR;"
        "$s.IconLocation=$env:DO_TARGET+',0';$s.Description='Keeps your Downloads folder tidy';$s.Save()"
    )
    env = {**os.environ, "DO_LINK": str(link), "DO_TARGET": str(target), "DO_DIR": str(target.parent)}
    link.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                   env=env, check=True, capture_output=True, creationflags=NO_WINDOW, timeout=60)


def _exe_unlocked(path: Path) -> bool:
    if not path.exists():
        return True
    try:
        with open(path, "r+b"):
            return True
    except OSError:
        return False


def stop_running_app(timeout: float = 10) -> None:
    """Ask a running copy to quit (it listens on a local-only port)."""
    try:
        with socket.create_connection(("127.0.0.1", INSTANCE_PORT), timeout=2) as conn:
            conn.sendall(b"quit")
    except OSError:
        return  # not running
    deadline = time.time() + timeout
    while time.time() < deadline and not _exe_unlocked(INSTALLED_EXE):
        time.sleep(0.3)
    time.sleep(0.5)


def _register_uninstall(exe: Path) -> None:
    import winreg

    size_kb = max(1, exe.stat().st_size // 1024)
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, UNINSTALL_KEY) as key:
        for name, value in {
            "DisplayName": APP_NAME,
            "DisplayVersion": __version__,
            "Publisher": APP_NAME,
            "DisplayIcon": f'"{exe}",0',
            "InstallLocation": str(exe.parent),
            "UninstallString": f'"{exe}" --uninstall',
            "QuietUninstallString": f'"{exe}" --uninstall --quiet',
        }.items():
            winreg.SetValueEx(key, name, 0, winreg.REG_SZ, value)
        for name, value in {"NoModify": 1, "NoRepair": 1, "EstimatedSize": size_kb}.items():
            winreg.SetValueEx(key, name, 0, winreg.REG_DWORD, value)


def install(start_at_login: bool, desktop_shortcut: bool) -> Path:
    source = Path(sys.executable)
    INSTALL_DIR.mkdir(parents=True, exist_ok=True)
    if not same_path(source, INSTALLED_EXE):
        stop_running_app()
        if INSTALLED_EXE.exists():
            try:
                INSTALLED_EXE.unlink()
            except PermissionError:  # still running - Windows allows renaming it out of the way
                old = INSTALLED_EXE.with_suffix(".old")
                old.unlink(missing_ok=True)
                INSTALLED_EXE.rename(old)
        shutil.copy2(source, INSTALLED_EXE)
    start_menu, desktop = shortcut_paths()
    _make_shortcut(start_menu, INSTALLED_EXE)
    if desktop_shortcut:
        _make_shortcut(desktop, INSTALLED_EXE)
    else:
        desktop.unlink(missing_ok=True)
    _register_uninstall(INSTALLED_EXE)
    autostart.set_enabled(start_at_login, command=[str(INSTALLED_EXE)])
    return INSTALLED_EXE


def cleanup_after_update() -> None:
    try:
        INSTALLED_EXE.with_suffix(".old").unlink(missing_ok=True)
    except OSError:
        pass


def uninstall(remove_settings: bool = False) -> None:
    import winreg

    stop_running_app()
    autostart.disable()
    for link in shortcut_paths():
        link.unlink(missing_ok=True)
    try:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, UNINSTALL_KEY)
    except FileNotFoundError:
        pass
    if remove_settings:
        shutil.rmtree(app_data_dir(), ignore_errors=True)
    if INSTALL_DIR.name == APP_NAME and INSTALL_DIR.parent.name == "Programs":
        # This program may be running from that folder - remove it a few seconds after we exit.
        subprocess.Popen(
            f'cmd /c ping 127.0.0.1 -n 4 >nul & rmdir /s /q "{INSTALL_DIR}"',
            cwd=os.environ.get("TEMP") or str(Path.home()),
            creationflags=DETACHED | NO_WINDOW,
        )


def _window(title: str):
    import tkinter as tk

    root = tk.Tk()
    root.title(title)
    try:
        from PIL import ImageTk

        from .icons import make_icon

        root._icon = ImageTk.PhotoImage(make_icon(64))
        root.iconphoto(True, root._icon)
    except Exception:
        pass
    return root


class _InstallerApi:
    """Called from the installer page (pywebview)."""

    def __init__(self) -> None:
        self._window = None
        self.code = 1

    def info(self) -> dict:
        return {
            "version": __version__,
            "location": str(INSTALL_DIR),
            "updating": INSTALLED_EXE.exists(),
            "desktop": shortcut_paths()[1].exists(),
        }

    def install(self, options: dict) -> dict:
        try:
            exe = install(bool(options.get("login", True)), bool(options.get("desktop", False)))
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
        self.code = 0
        if options.get("open", True):
            subprocess.Popen([str(exe)], cwd=str(exe.parent), creationflags=DETACHED)
        return {"ok": True}

    def close(self) -> None:
        if self._window:
            self._window.destroy()


def _run_web_installer() -> int | None:
    """The modern installer window. Returns None if the system web view can't be used."""
    try:
        import webview
    except Exception:
        return None
    api = _InstallerApi()
    try:
        window = webview.create_window(
            f"Install {APP_NAME}", html=INSTALLER_PAGE, js_api=api, width=600, height=520,
            resizable=False, background_color="#04060b", on_top=True, text_select=False,
        )
        api._window = window

        def release_on_top(*_args) -> None:
            def later():
                time.sleep(0.8)
                try:
                    window.on_top = False
                except Exception:
                    pass
            threading.Thread(target=later, daemon=True).start()

        window.events.shown += release_on_top
        webview.start(private_mode=True)
    except Exception:
        return None
    return api.code


def run_silent_update() -> int:
    """`--install --quiet`: used by automatic updates. Keeps the user's choices, no windows."""
    try:
        exe = install(start_at_login=autostart.is_enabled() or not INSTALLED_EXE.exists(),
                      desktop_shortcut=shortcut_paths()[1].exists())
    except Exception:
        return 1
    subprocess.Popen([str(exe)], cwd=str(exe.parent), creationflags=DETACHED)
    return 0


def run_installer() -> int:
    code = _run_web_installer()
    if code is not None:
        return code
    return _run_tk_installer()


def _run_tk_installer() -> int:
    """Classic installer window (fallback when the system web view isn't available)."""
    import tkinter as tk
    from tkinter import messagebox, ttk

    updating = INSTALLED_EXE.exists()
    verb = "Update" if updating else "Install"
    root = _window(f"{verb} {APP_NAME}")
    root.resizable(False, False)
    frame = ttk.Frame(root, padding=22)
    frame.pack(fill="both", expand=True)

    ttk.Label(frame, text=f"{APP_NAME} {__version__}", font=("Segoe UI", 15, "bold")).pack(anchor="w")
    ttk.Label(
        frame, justify="left", wraplength=440,
        text=("Sorts every new download into the right folder and gives it a clear name.\n\n"
              "Installs just for you - no administrator password needed.\n"
              f"Location: {INSTALL_DIR}"),
    ).pack(anchor="w", pady=(8, 14))

    v_login = tk.BooleanVar(value=True)
    v_desktop = tk.BooleanVar(value=shortcut_paths()[1].exists())
    v_open = tk.BooleanVar(value=True)
    ttk.Checkbutton(frame, text="Start automatically when I log in (recommended)", variable=v_login).pack(anchor="w")
    ttk.Checkbutton(frame, text="Add a desktop shortcut", variable=v_desktop).pack(anchor="w")
    ttk.Checkbutton(frame, text=f"Open {APP_NAME} when done", variable=v_open).pack(anchor="w")

    result = {"code": 1}

    def do_install() -> None:
        root.config(cursor="watch")
        root.update()
        try:
            exe = install(bool(v_login.get()), bool(v_desktop.get()))
        except Exception as exc:
            root.config(cursor="")
            messagebox.showerror(APP_NAME, f"Installation failed:\n{exc}")
            return
        if v_open.get():
            subprocess.Popen([str(exe)], cwd=str(exe.parent), creationflags=DETACHED)
        messagebox.showinfo(
            APP_NAME,
            f"{APP_NAME} is {'updated' if updating else 'installed'}.\n\n"
            "- It's in the Start menu.\n"
            "- Its icon sits by the clock (click ^ if hidden). Right-click it for options.\n"
            "- To remove it: Settings > Apps > Installed apps.",
        )
        result["code"] = 0
        root.destroy()

    buttons = ttk.Frame(frame)
    buttons.pack(fill="x", pady=(18, 0))
    ttk.Button(buttons, text="Cancel", command=root.destroy).pack(side="right")
    install_button = ttk.Button(buttons, text=verb, command=do_install)
    install_button.pack(side="right", padx=8)
    install_button.focus_set()
    root.bind("<Return>", lambda _e: do_install())
    root.lift()
    root.attributes("-topmost", True)
    root.after(400, lambda: root.attributes("-topmost", False))
    root.mainloop()
    return result["code"]


def run_uninstaller(quiet: bool = False) -> int:
    if quiet:
        uninstall(remove_settings=False)
        return 0
    from tkinter import messagebox

    root = _window(f"Uninstall {APP_NAME}")
    root.withdraw()
    if not messagebox.askyesno(APP_NAME, f"Remove {APP_NAME} from this computer?\n\n"
                                         "Files it already organized stay where they are."):
        return 1
    remove_settings = messagebox.askyesno(
        APP_NAME, "Also delete your settings, rules and activity log?\n\nChoose No to keep them for a later reinstall.",
        default="no")
    uninstall(remove_settings)
    messagebox.showinfo(APP_NAME, f"{APP_NAME} has been removed.")
    root.destroy()
    return 0


INSTALLER_PAGE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>Install TidyDrop</title>
<meta name="generator" content="TidyDrop __VERSION__">
<meta name="tidydrop-origin" content="__ORIGIN__">
<meta name="license" content="__LICENSE_ID__">
<meta name="copyright" content="__COPYRIGHT__ (__PROJECT_URL__)">
<style>
:root{--line2:rgba(185,206,245,.14);--line:rgba(185,206,245,.10);--text:#e9eefb;--soft:#b8c3dc;--muted:#8693b1;--dim:#5f6b89;
  --teal:#2ed3b7;--cyan:#72ceff;--rose:#ff5e7e;
  --ui:"SF Pro Display",-apple-system,BlinkMacSystemFont,"Segoe UI Variable Display","Segoe UI",sans-serif;
  --mono:"SF Mono","JetBrains Mono",ui-monospace,Menlo,Consolas,monospace}
*{box-sizing:border-box}
html,body{margin:0;height:100%;color:var(--text);font:13px/1.5 var(--ui);-webkit-font-smoothing:antialiased;user-select:none;overflow:hidden;
  background:radial-gradient(520px 260px at 85% 0%,rgba(46,211,183,.13),transparent 70%),#070b15}
.wrap{height:100%;display:flex;flex-direction:column;padding:26px 28px 22px}
.hero{display:flex;align-items:center;gap:16px}
.mark{width:58px;height:58px;border-radius:16px;display:grid;place-items:center;flex:none;
  background:linear-gradient(180deg,#121a2e,#060a14);border:1px solid var(--line2);
  box-shadow:inset 0 1px 0 rgba(255,255,255,.12),0 0 34px rgba(46,211,183,.16)}
h1{margin:0;font-size:22px;letter-spacing:.2px}
.ver{font:500 12px var(--mono);color:var(--muted);border:1px solid var(--line2);border-radius:6px;padding:1px 7px;margin-left:8px;vertical-align:3px}
.tag{color:var(--muted);margin-top:3px}
.card{position:relative;margin-top:20px;border-radius:14px;border:1px solid var(--line2);padding:6px 16px;
  background:linear-gradient(180deg,rgba(17,25,45,.88),rgba(10,15,28,.94));box-shadow:inset 0 1px 0 rgba(255,255,255,.11)}
.card::after{content:"";position:absolute;left:16px;right:16px;top:-1px;height:1.5px;background:linear-gradient(90deg,transparent,#2ed3b7,transparent);opacity:.75}
.row{display:flex;align-items:center;gap:12px;padding:11px 0;border-top:1px solid var(--line)}
.row:first-child{border-top:0}
.row .t{flex:1}.row small{display:block;color:var(--muted);font-size:12px}
.sw{all:unset;cursor:pointer;position:relative;width:38px;height:22px;border-radius:999px;background:#141c30;border:1px solid var(--line2);transition:background .2s}
.sw::after{content:"";position:absolute;top:2px;left:2px;width:16px;height:16px;border-radius:50%;background:#7f8aa6;transition:transform .22s cubic-bezier(.3,.7,.2,1),background .2s}
.sw[aria-checked="true"]{background:linear-gradient(180deg,#2ed3b7,#1fa892);border-color:rgba(46,211,183,.7)}
.sw[aria-checked="true"]::after{transform:translateX(16px);background:#fff}
.loc{margin-top:14px;font:12px var(--mono);color:var(--muted);display:flex;gap:8px;align-items:center}
.loc span{color:var(--cyan);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.chips{display:flex;gap:8px;margin-top:10px;flex-wrap:wrap}
.chip{font:600 12px var(--mono);letter-spacing:.5px;color:var(--teal);border:1px solid rgba(46,211,183,.3);background:rgba(46,211,183,.08);border-radius:999px;padding:3px 10px}
.grow{flex:1}
.bar{display:flex;gap:10px;justify-content:flex-end;align-items:center}
.btn{all:unset;cursor:pointer;display:inline-flex;align-items:center;gap:8px;padding:9px 18px;border-radius:10px;font-size:13px;color:var(--soft);
  border:1px solid var(--line2);background:linear-gradient(180deg,rgba(23,32,55,.85),rgba(12,18,32,.9));box-shadow:inset 0 1px 0 rgba(255,255,255,.08)}
.btn:hover{color:#fff}
.btn.primary{color:#04110e;font-weight:600;border-color:rgba(46,211,183,.6);background:linear-gradient(180deg,#45e6c9,#22b79d);
  box-shadow:inset 0 1px 0 rgba(255,255,255,.35),0 8px 22px rgba(46,211,183,.2)}
.btn[disabled]{opacity:.5;pointer-events:none}
.err{color:#ffc0cd;font-size:12.5px;margin-right:auto}
.spin{width:14px;height:14px;border-radius:50%;border:2px solid rgba(4,17,14,.25);border-top-color:#04110e;animation:r .8s linear infinite;display:none}
@keyframes r{to{transform:rotate(360deg)}}
.done{display:none}
.legal{font:12px var(--mono);color:var(--dim);line-height:1.6;margin-bottom:12px}
.done li{display:flex;gap:10px;align-items:center;padding:8px 0;border-top:1px solid var(--line);color:var(--soft)}
.done li:first-child{border-top:0}.done ul{list-style:none;margin:0;padding:0}
.done svg{color:var(--teal);flex:none}
</style></head><body><div class="wrap">
<div class="hero">
  <div class="mark"><svg width="32" height="32" viewBox="0 0 24 24" fill="none" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round">
    <defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#2ed3b7"/><stop offset="1" stop-color="#72ceff"/></linearGradient></defs>
    <path d="M3.5 8.5a2 2 0 0 1 2-2h4l2 2h7a2 2 0 0 1 2 2v7a2 2 0 0 1-2 2h-13a2 2 0 0 1-2-2z" stroke="url(#g)"/><path d="M12 10.5v5m-2.3-2.2L12 15.6l2.3-2.3" stroke="url(#g)"/></svg></div>
  <div><h1><span id="verb">Install</span> TidyDrop<span class="ver" id="ver">v1.0.0</span></h1>
    <div class="tag">Sorts every new download into the right folder and gives it a clear name.</div></div>
</div>

<div id="setup">
  <div class="card">
    <div class="row"><div class="t">Start automatically when I log in<small>Recommended, so new downloads are always sorted</small></div>
      <button class="sw" role="switch" id="login" aria-checked="true"></button></div>
    <div class="row"><div class="t">Add a desktop shortcut</div><button class="sw" role="switch" id="desktop" aria-checked="false"></button></div>
    <div class="row"><div class="t">Open TidyDrop when done</div><button class="sw" role="switch" id="open" aria-checked="true"></button></div>
  </div>
  <div class="loc">Installs to <span id="loc"></span></div>
  <div class="chips"><span class="chip">NO ADMIN PASSWORD</span><span class="chip">TRASH-ONLY + UNDO</span><span class="chip">100% LOCAL</span></div>
</div>

<div class="done card" id="done"><ul>
  <li><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m5 12.5 4.5 4.5L19 7.5"/></svg>Added to the Start menu</li>
  <li><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m5 12.5 4.5 4.5L19 7.5"/></svg>Its icon sits by the clock. Click ^ if it's hidden, right-click it for options</li>
  <li><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m5 12.5 4.5 4.5L19 7.5"/></svg>Remove it any time in Settings &gt; Apps &gt; Installed apps</li>
</ul></div>

<div class="grow"></div>
<div class="legal">Free for personal use · PolyForm Noncommercial 1.0.0 · __COPYRIGHT__<br>
  Paid for this? It's free. Official download: github.com/walidriachy/tidydrop</div>
<div class="bar"><span class="err" id="err"></span>
  <button class="btn" id="cancel">Cancel</button>
  <button class="btn primary" id="go"><span class="spin" id="spin"></span><span id="goText">Install</span></button></div>
</div>
<script>
const $ = s => document.querySelector(s);
const ready = () => new Promise(r => (window.pywebview && window.pywebview.api) ? r() : window.addEventListener("pywebviewready", r, {once:true}));
document.querySelectorAll(".sw").forEach(el => el.onclick = () => el.setAttribute("aria-checked", el.getAttribute("aria-checked") !== "true"));
const on = id => $("#"+id).getAttribute("aria-checked") === "true";
let finished = false;
(async () => {
  await ready(); const i = await pywebview.api.info();
  $("#ver").textContent = "v" + i.version; $("#loc").textContent = i.location;
  if (i.updating){ $("#verb").textContent = "Update"; $("#goText").textContent = "Update"; document.title = "Update TidyDrop"; }
  $("#desktop").setAttribute("aria-checked", i.desktop);
})();
$("#cancel").onclick = () => pywebview.api.close();
$("#go").onclick = async () => {
  if (finished) return pywebview.api.close();
  $("#go").setAttribute("disabled",""); $("#cancel").setAttribute("disabled",""); $("#spin").style.display = "inline-block"; $("#err").textContent = "";
  const r = await pywebview.api.install({login: on("login"), desktop: on("desktop"), open: on("open")});
  $("#spin").style.display = "none"; $("#go").removeAttribute("disabled");
  if (!r.ok){ $("#err").textContent = "Installation failed: " + r.error; $("#cancel").removeAttribute("disabled"); return; }
  finished = true; $("#setup").style.display = "none"; $("#done").style.display = "block";
  $("#verb").textContent = $("#goText").textContent === "Update" ? "Updated" : "Installed";
  $("#goText").textContent = "Done"; $("#cancel").style.display = "none";
};
document.addEventListener("keydown", e => { if (e.key === "Enter") $("#go").click(); if (e.key === "Escape" && !finished) pywebview.api.close(); });
</script></body></html>
"""

from . import COPYRIGHT, LICENSE_ID, ORIGIN, PROJECT_URL  # noqa: E402

for _key, _value in {"__VERSION__": __version__, "__ORIGIN__": ORIGIN, "__LICENSE_ID__": LICENSE_ID,
                     "__COPYRIGHT__": COPYRIGHT, "__PROJECT_URL__": PROJECT_URL}.items():
    INSTALLER_PAGE = INSTALLER_PAGE.replace(_key, _value)
