"""Altyazı Editörü - otomatik güncelleme (GitHub Releases).

Akış:
  1) check_latest()  -> GitHub'daki son sürümü sorar
  2) download()      -> bu platformun zip dosyasını indirir
  3) prepare_install() -> zip'i açar, eski programı yenisiyle değiştirecek
                          küçük bir betik hazırlar; program kapanınca betik çalışır.
"""
import json
import os
import platform
import re
import shutil
import ssl
import subprocess
import sys
import tempfile
import urllib.request
import zipfile

APP_NAME = "AltyaziEditoru"
USER_AGENT = "AltyaziEditoru-Updater"


# ---------- sürüm karşılaştırma ----------
def parse_version(v):
    """'v1.2.3' / '1.2' -> (1, 2, 3). Tanınmayan kısım 0 sayılır."""
    nums = [int(x) for x in re.findall(r"\d+", str(v))[:3]]
    return tuple(nums + [0] * (3 - len(nums)))


def is_newer(remote, local):
    return parse_version(remote) > parse_version(local)


# ---------- platform ----------
def asset_name():
    """Bu bilgisayar için indirilecek dosyanın adı."""
    if sys.platform == "win32":
        return f"{APP_NAME}-windows.zip"
    if sys.platform == "darwin":
        arch = "arm64" if platform.machine().lower() in ("arm64", "aarch64") else "intel"
        return f"{APP_NAME}-mac-{arch}.zip"
    return f"{APP_NAME}-linux.zip"


def is_frozen():
    return bool(getattr(sys, "frozen", False))


def install_target():
    """Değiştirilecek kurulum: Windows'ta program klasörü, Mac'te .app paketi."""
    exe = os.path.abspath(sys.executable)
    if sys.platform == "darwin":
        p = exe
        while p and p != "/" and not p.endswith(".app"):
            p = os.path.dirname(p)
        return p if p.endswith(".app") else None
    return os.path.dirname(exe)


# ---------- ağ ----------
def _ssl_context():
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


def _open(url, timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT,
                                               "Accept": "application/vnd.github+json"})
    return urllib.request.urlopen(req, timeout=timeout, context=_ssl_context())


def check_latest(repo):
    """GitHub'daki son sürüm. Dönüş: {'version','notes','url','size','page'} ya da None."""
    with _open(f"https://api.github.com/repos/{repo}/releases/latest") as r:
        data = json.loads(r.read().decode("utf-8"))
    want = asset_name()
    asset = next((a for a in data.get("assets", []) if a.get("name") == want), None)
    if not asset:
        return None
    return {
        "version": data.get("tag_name", "").lstrip("vV"),
        "notes": (data.get("body") or "").strip(),
        "url": asset["browser_download_url"],
        "size": asset.get("size", 0),
        "page": data.get("html_url", ""),
    }


def download(url, dest, progress=None, cancelled=lambda: False):
    """Dosyayı indirir. progress(indirilen, toplam) çağrılır."""
    with _open(url, timeout=60) as r, open(dest, "wb") as f:
        total = int(r.headers.get("Content-Length") or 0)
        got = 0
        while True:
            if cancelled():
                raise InterruptedError("İndirme iptal edildi")
            chunk = r.read(256 * 1024)
            if not chunk:
                break
            f.write(chunk)
            got += len(chunk)
            if progress:
                progress(got, total)
    return dest


# ---------- kurulum ----------
def _extract(zip_path, out_dir):
    if sys.platform == "darwin":
        # ditto, .app içindeki izinleri ve bağlantıları korur
        subprocess.run(["ditto", "-x", "-k", zip_path, out_dir], check=True)
    else:
        with zipfile.ZipFile(zip_path) as z:
            z.extractall(out_dir)
            if sys.platform != "win32":  # çalıştırma izinlerini geri yükle
                for info in z.infolist():
                    mode = (info.external_attr >> 16) & 0o777
                    if mode:
                        os.chmod(os.path.join(out_dir, info.filename), mode)


def _find_new_root(out_dir):
    """Açılan zip içinde yeni programı bulur."""
    for root, dirs, files in os.walk(out_dir):
        if sys.platform == "darwin":
            for d in dirs:
                if d.endswith(".app"):
                    return os.path.join(root, d)
        elif f"{APP_NAME}.exe" in files or APP_NAME in files:
            return root
    return None


def prepare_install(zip_path, target=None, pid=None):
    """Yeni sürümü açar ve değiştirme betiğini yazar. Dönüş: çalıştırılacak komut listesi.
    Betik, program kapandıktan sonra eski dosyaları yenileriyle değiştirip programı yeniden açar."""
    target = target or install_target()
    if not target:
        raise RuntimeError("Kurulum klasörü bulunamadı.")
    pid = pid or os.getpid()
    work = tempfile.mkdtemp(prefix="altyazi_update_")
    out = os.path.join(work, "yeni")
    os.makedirs(out)
    _extract(zip_path, out)
    new_root = _find_new_root(out)
    if not new_root:
        raise RuntimeError("İndirilen pakette program bulunamadı.")

    if sys.platform == "win32":
        exe = os.path.join(target, f"{APP_NAME}.exe")
        log = os.path.join(work, "guncelleme.log")
        bat = os.path.join(tempfile.gettempdir(), f"altyazi_update_{pid}.bat")
        script = f"""@echo off
chcp 65001 >nul
:bekle
tasklist /FI "PID eq {pid}" 2>nul | find "{pid}" >nul && (timeout /t 1 /nobreak >nul & goto bekle)
robocopy "{new_root}" "{target}" /MIR /R:5 /W:1 /NFL /NDL /NJH /NJS > "{log}"
if %ERRORLEVEL% GEQ 8 (
  start "" "{exe}"
  exit /b 1
)
start "" "{exe}"
rmdir /s /q "{work}"
del "%~f0"
"""
        with open(bat, "w", encoding="utf-8") as f:
            f.write(script)
        return ["cmd", "/c", bat]

    # macOS (ve diğerleri)
    sh = os.path.join(tempfile.gettempdir(), f"altyazi_update_{pid}.sh")
    if sys.platform == "darwin":
        swap = f'''rm -rf "{target}.eski"
mv "{target}" "{target}.eski" && mv "{new_root}" "{target}" && rm -rf "{target}.eski" || mv "{target}.eski" "{target}"
xattr -dr com.apple.quarantine "{target}" 2>/dev/null
open "{target}"'''
    else:
        swap = f'''rm -rf "{target}"
cp -R "{new_root}" "{target}"
"{target}/{APP_NAME}" &'''
    script = f"""#!/bin/sh
while kill -0 {pid} 2>/dev/null; do sleep 0.5; done
{swap}
rm -rf "{work}"
rm -f "$0"
"""
    with open(sh, "w", encoding="utf-8") as f:
        f.write(script)
    os.chmod(sh, 0o755)
    return ["/bin/sh", sh]


def launch_detached(cmd):
    """Betiği programdan bağımsız başlatır (program kapanınca da çalışmaya devam eder)."""
    if sys.platform == "win32":
        flags = 0x00000008 | 0x00000200 | 0x08000000  # DETACHED | NEW_GROUP | NO_WINDOW
        subprocess.Popen(cmd, creationflags=flags, close_fds=True)
    else:
        subprocess.Popen(cmd, start_new_session=True, close_fds=True,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
