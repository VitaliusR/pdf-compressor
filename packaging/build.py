#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Сборка портативных версий «Сжатие PDF» для Windows x64 и Linux x64.

Запускается на Linux x86-64 (или в WSL), нужен только Python 3.9+ и интернет.
Ничего не ставит в систему: всё скачивается в папку _build/.

    python3 packaging/build.py                    # обе сборки
    python3 packaging/build.py --version 1.2.0    # с номером версии
    python3 packaging/build.py --only windows     # только Windows

Результат — в папке dist/:
    PDF-Compressor-<версия>-Windows-x64.zip
    PDF-Compressor-<версия>-Linux-x64.tar.gz
    SHA256SUMS.txt

Откуда что берётся:
  * Python 3.12 и Tcl/Tk — пакеты conda-forge (переносимые, Linux-сборки работают
    на glibc 2.17+), ставятся программой micromamba для обеих платформ;
  * PyMuPDF — готовые wheel-пакеты с PyPI;
  * PDF-Compressor.exe — маленький запускатель из packaging/launcher, собирается
    компилятором Zig (пакет ziglang с PyPI). Если не собрался — остаётся .bat.
"""
import argparse
import fnmatch
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tarfile
import urllib.request
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PKG = os.path.join(ROOT, "packaging")
SRC = os.path.join(ROOT, "src")

# --- закреплённые версии -----------------------------------------------------
MICROMAMBA = "2.3.0-0"
PYTHON = "3.12"
PYMUPDF = "1.26.0"          # последняя версия с wheel manylinux2014 (glibc 2.17)
LINUX_SPECS = [f"python={PYTHON}", "tk=8.6.13=xft*", "xorg-libxft", "xorg-libx11",
               "xorg-libxrender", "fontconfig", "freetype"]
WIN_SPECS = [f"python={PYTHON}", "tk"]
WHEEL_TAGS = {
    "linux": ["manylinux2014_x86_64", "manylinux_2_17_x86_64"],
    "windows": ["win_amd64"],
}

# --- что выкидываем из окружений (лишнее для работы программы) ----------------
COMMON_DROP = [
    "conda-meta", "include", "**/test", "**/tests", "**/idlelib", "**/ensurepip",
    "**/lib2to3", "**/turtledemo", "**/pydoc_data", "**/__pycache__",
    "**/site-packages/pip", "**/site-packages/pip-*", "**/site-packages/setuptools",
    "**/site-packages/setuptools-*", "**/site-packages/wheel", "**/site-packages/wheel-*",
    "**/site-packages/packaging", "**/site-packages/packaging-*",
    "**/site-packages/_distutils_hack", "**/site-packages/distutils-precedence.pth",
    "**/site-packages/pkg_resources", "**/site-packages/README.txt",
    "**/pymupdf/mupdf-devel", "**/*.pdb", "**/*.a", "**/*.lib", "**/pkgconfig", "**/cmake",
    "**/tk8.6/demos", "**/itcl4*", "**/sqlite3.*[0-9]", "**/tdbc*", "**/thread2*",
]
LINUX_DROP = COMMON_DROP + [
    "share/man", "share/doc", "share/info", "share/terminfo", "share/locale",
    "share/tabset", "share/gtk-doc", "share/aclocal", "share/bash-completion", "share/zstd",
    "ssl", "lib/python3.12/config-3.12-*", "lib/libpython3.12.so*", "lib/python3.12/venv",
    "fonts/Inconsolata*", "fonts/SourceCodePro*", "fonts/Ubuntu*", "fonts/DejaVuSansMono*",
    "x86_64-conda*", "compiler_compat", "man", "var",
]
LINUX_KEEP_BIN = {"python3.12", "python3", "python"}
WIN_DROP = COMMON_DROP + [
    "libs", "Scripts", "Tools", "share", "lib", "Library/include", "Library/share",
    "Library/ssl", "Library/lib/*.sh", "Library/bin/*.exe", "Library/lib/tcl8.6/tzdata",
    "Lib/venv", "etc",
]


def log(msg):
    print(f"\n=== {msg}", flush=True)


def run(cmd, **kw):
    print("+", " ".join(cmd), flush=True)
    subprocess.run(cmd, check=True, **kw)


def download(url, dst):
    if os.path.exists(dst):
        return dst
    print("скачиваю", url, flush=True)
    tmp = dst + ".part"
    try:
        with urllib.request.urlopen(url, timeout=120) as r, open(tmp, "wb") as f:
            shutil.copyfileobj(r, f)
    except Exception as e:  # например, корпоративный прокси со своим сертификатом
        if not shutil.which("curl"):
            raise
        print("urllib не смог (", e, "), пробую curl", flush=True)
        run(["curl", "-fsSL", "-o", tmp, url])
    os.replace(tmp, dst)
    return dst


def get_micromamba(work):
    exe = os.path.join(work, "micromamba", "bin", "micromamba")
    if not os.path.exists(exe):
        arc = download(f"https://conda.anaconda.org/conda-forge/linux-64/"
                       f"micromamba-{MICROMAMBA}.tar.bz2",
                       os.path.join(work, f"micromamba-{MICROMAMBA}.tar.bz2"))
        with tarfile.open(arc) as t:
            t.extractall(os.path.join(work, "micromamba"))
        os.chmod(exe, 0o755)
    return exe


def create_env(mm, work, prefix, platform, specs):
    if os.path.isdir(os.path.join(prefix, "conda-meta")):
        print("окружение уже есть:", prefix)
        return
    env = dict(os.environ, MAMBA_ROOT_PREFIX=os.path.join(work, "mamba-root"),
               CONDA_SUBDIR=platform)
    run([mm, "create", "-y", "-q", "-p", prefix, "--platform", platform,
         "-c", "conda-forge", "--override-channels", *specs], env=env)


def install_pymupdf(work, target, site_packages):
    dest = os.path.join(work, "wheels", target)
    os.makedirs(dest, exist_ok=True)
    if not any(f.endswith(".whl") for f in os.listdir(dest)):
        cmd = [sys.executable, "-m", "pip", "download", f"pymupdf=={PYMUPDF}",
               "--only-binary=:all:", "--no-deps", "--python-version", PYTHON, "-d", dest]
        for tag in WHEEL_TAGS[target]:
            cmd += ["--platform", tag]
        run(cmd)
    whl = next(os.path.join(dest, f) for f in os.listdir(dest) if f.endswith(".whl"))
    print("распаковываю", os.path.basename(whl), "->", site_packages)
    with zipfile.ZipFile(whl) as z:  # установка wheel = распаковка
        z.extractall(site_packages)


def build_launcher(work, version):
    """PDF-Compressor.exe через Zig. Возвращает путь или None."""
    out = os.path.join(work, "launcher", "PDF-Compressor.exe")
    import importlib.util
    if importlib.util.find_spec("ziglang") is None:
        try:
            run([sys.executable, "-m", "pip", "install", "-q", "ziglang"])
        except subprocess.CalledProcessError:
            print("!!! не удалось установить ziglang — будет только .bat")
            return None
    d = os.path.join(work, "launcher")
    os.makedirs(d, exist_ok=True)
    for f in ("launcher.c", "icon.ico"):
        shutil.copy2(os.path.join(PKG, "launcher", f), os.path.join(d, f))
    nums = (re.findall(r"\d+", version) + ["0", "0", "0", "0"])[:4]
    with open(os.path.join(PKG, "launcher", "launcher.rc"), encoding="utf-8") as f:
        rc = f.read().replace("@VERSION@", version).replace("@VERSION_COMMA@", ",".join(nums))
    with open(os.path.join(d, "launcher.rc"), "w", encoding="utf-8") as f:
        f.write(rc)
    try:
        run([sys.executable, "-m", "ziglang", "cc", "-target", "x86_64-windows-gnu", "-O2",
             "-s", "-municode", "-Wl,--subsystem,windows", "-o", out,
             "launcher.c", "launcher.rc"], cwd=d)
        return out
    except subprocess.CalledProcessError:
        print("!!! запускатель не собрался — будет только .bat")
        return None


# --- сборка папок ---------------------------------------------------------------
def matches(rel, patterns):
    rel = rel.replace(os.sep, "/")
    name = rel.split("/")[-1]
    for p in patterns:
        if fnmatch.fnmatchcase(rel, p):
            return True
        if p.startswith("**/") and fnmatch.fnmatchcase(name, p[3:]):
            return True
    return False


def copy_tree(src, dst, drop, keep_bin=None):
    n = 0
    for root, dirs, files in os.walk(src):
        rr = os.path.relpath(root, src)
        rr = "" if rr == "." else rr
        dirs[:] = [d for d in dirs if not matches(os.path.join(rr, d), drop)]
        os.makedirs(os.path.join(dst, rr), exist_ok=True)
        for f in files:
            rel = os.path.join(rr, f)
            if matches(rel, drop):
                continue
            if keep_bin is not None and rr == "bin" and f not in keep_bin:
                continue
            s, d = os.path.join(src, rel), os.path.join(dst, rel)
            if os.path.islink(s):
                os.symlink(os.readlink(s), d)
            else:
                shutil.copy2(s, d)
            n += 1
    return n


def copy_app(dst, version):
    os.makedirs(os.path.join(dst, "app"), exist_ok=True)
    with open(os.path.join(SRC, "pdf_compressor.py"), encoding="utf-8") as f:
        code = f.read()
    code, k = re.subn(r'^APP_VERSION = ".*"$', f'APP_VERSION = "{version}"', code, count=1,
                      flags=re.M)
    assert k == 1, "не нашёл APP_VERSION в pdf_compressor.py"
    with open(os.path.join(dst, "app", "pdf_compressor.py"), "w", encoding="utf-8",
              newline="\n") as f:
        f.write(code)
    shutil.copy2(os.path.join(SRC, "icon.png"), os.path.join(dst, "app", "icon.png"))
    shutil.copy2(os.path.join(ROOT, "LICENSE"), os.path.join(dst, "LICENSE.txt"))
    shutil.copy2(os.path.join(ROOT, "THIRD_PARTY.md"), os.path.join(dst, "THIRD_PARTY.md"))


def write_text(src, dst, crlf=False, bom=False):
    with open(src, encoding="utf-8") as f:
        t = f.read().replace("\r\n", "\n")
    if crlf:
        t = t.replace("\n", "\r\n")
    with open(dst, "w", encoding="utf-8-sig" if bom else "utf-8", newline="") as f:
        f.write(t)


def assemble_linux(work, out_dir, name, version):
    out = os.path.join(out_dir, name)
    shutil.rmtree(out, ignore_errors=True)
    n = copy_tree(os.path.join(work, "env-linux"), os.path.join(out, "runtime"), LINUX_DROP,
                  LINUX_KEEP_BIN)
    os.makedirs(os.path.join(out, "runtime", "etc", "fonts"), exist_ok=True)
    shutil.copy2(os.path.join(PKG, "files", "portable.conf"),
                 os.path.join(out, "runtime", "etc", "fonts", "portable.conf"))
    copy_app(out, version)
    for f in ("pdf-compressor.sh", "create-menu-shortcut.sh"):
        write_text(os.path.join(PKG, "files", f), os.path.join(out, f))
        os.chmod(os.path.join(out, f), 0o755)
    write_text(os.path.join(PKG, "files", "README.txt"), os.path.join(out, "README.txt"))
    print(f"Linux: {n} файлов")
    return out


def assemble_windows(work, out_dir, name, version, launcher):
    out = os.path.join(out_dir, name)
    shutil.rmtree(out, ignore_errors=True)
    n = copy_tree(os.path.join(work, "env-win"), os.path.join(out, "runtime"), WIN_DROP)
    copy_app(out, version)
    if launcher:
        shutil.copy2(launcher, os.path.join(out, "PDF-Compressor.exe"))
    write_text(os.path.join(PKG, "files", "PDF-Compressor.bat"),
               os.path.join(out, "PDF-Compressor.bat"), crlf=True)
    write_text(os.path.join(PKG, "files", "README.txt"), os.path.join(out, "README.txt"),
               crlf=True, bom=True)
    for f in ("LICENSE.txt", "THIRD_PARTY.md"):
        write_text(os.path.join(out, f), os.path.join(out, f), crlf=True)
    print(f"Windows: {n} файлов")
    return out


def precompile(folder, work):
    """Готовые .pyc — программа быстрее стартует (pyc одинаковы для Windows и Linux)."""
    py = None
    if sys.version_info[:2] == tuple(int(x) for x in PYTHON.split(".")):
        py = sys.executable
    else:
        cand = os.path.join(work, "env-linux", "bin", "python" + PYTHON)
        if os.path.exists(cand):
            py = cand
    if not py:
        print("(пропускаю предкомпиляцию: нет Python", PYTHON + ")")
        return
    subprocess.run([py, "-m", "compileall", "-q", "-j", "0", folder],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def make_zip(folder, archive):
    base = os.path.dirname(folder)
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for root, dirs, files in os.walk(folder):
            dirs.sort()
            for f in sorted(files):
                p = os.path.join(root, f)
                z.write(p, os.path.relpath(p, base))


def make_targz(folder, archive):
    def reset(ti):
        ti.uid = ti.gid = 0
        ti.uname = ti.gname = "root"
        return ti
    with tarfile.open(archive, "w:gz", compresslevel=9) as t:
        t.add(folder, arcname=os.path.basename(folder), filter=reset)


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def main():
    if not sys.platform.startswith("linux"):
        sys.exit("Сборка запускается на Linux x86-64 (или в WSL).")
    with open(os.path.join(SRC, "pdf_compressor.py"), encoding="utf-8") as f:
        default_ver = re.search(r'^APP_VERSION = "(.*)"$', f.read(), re.M).group(1)
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--version", default=default_ver)
    ap.add_argument("--only", choices=["windows", "linux"])
    ap.add_argument("--work", default=os.path.join(ROOT, "_build"))
    ap.add_argument("--dist", default=os.path.join(ROOT, "dist"))
    ap.add_argument("--no-archive", action="store_true", help="только папки, без архивов")
    a = ap.parse_args()
    version = a.version.lstrip("v")
    work, dist = os.path.abspath(a.work), os.path.abspath(a.dist)
    os.makedirs(work, exist_ok=True)
    os.makedirs(dist, exist_ok=True)
    targets = [a.only] if a.only else ["windows", "linux"]

    log("micromamba")
    mm = get_micromamba(work)
    archives = []
    if "linux" in targets:
        log("Linux: Python + Tk")
        prefix = os.path.join(work, "env-linux")
        create_env(mm, work, prefix, "linux-64", LINUX_SPECS)
        install_pymupdf(work, "linux", os.path.join(prefix, "lib", f"python{PYTHON}",
                                                    "site-packages"))
        log("Linux: сборка папки")
        name = f"PDF-Compressor-{version}-Linux-x64"
        folder = assemble_linux(work, dist, name, version)
        precompile(os.path.join(folder, "runtime"), work)
        if not a.no_archive:
            arc = os.path.join(dist, name + ".tar.gz")
            make_targz(folder, arc)
            archives.append(arc)
    if "windows" in targets:
        log("Windows: Python + Tk")
        prefix = os.path.join(work, "env-win")
        create_env(mm, work, prefix, "win-64", WIN_SPECS)
        install_pymupdf(work, "windows", os.path.join(prefix, "Lib", "site-packages"))
        log("Windows: запускатель .exe")
        launcher = build_launcher(work, version)
        log("Windows: сборка папки")
        name = f"PDF-Compressor-{version}-Windows-x64"
        folder = assemble_windows(work, dist, name, version, launcher)
        precompile(os.path.join(folder, "runtime"), work)
        if not a.no_archive:
            arc = os.path.join(dist, name + ".zip")
            make_zip(folder, arc)
            archives.append(arc)

    if archives:
        with open(os.path.join(dist, "SHA256SUMS.txt"), "w") as f:
            for arc in archives:
                f.write(f"{sha256(arc)}  {os.path.basename(arc)}\n")
        log("Готово")
        for arc in archives:
            print(f"{os.path.getsize(arc) / 1e6:6.1f} МБ  {arc}")


if __name__ == "__main__":
    main()
