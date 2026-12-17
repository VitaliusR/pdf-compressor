# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Заменяет в готовой Windows-сборке Tcl/Tk из conda-forge на Tcl/Tk из официального
Python с python.org.

Зачем: Tk из conda-forge (8.6.13) в некоторых средах Windows падает прямо при
загрузке (`import _tkinter`, ошибка 0xC0000005) — это воспроизводится на серверах
GitHub с Windows Server 2022 и 2025. Tk из python.org (8.6.15) в тех же условиях
работает, его используют практически все программы на Python для Windows.

Запускается на Windows официальным Python 3.12 с python.org (в GitHub Actions его
ставит actions/setup-python):

    python packaging\\use_pythonorg_tk.py dist\\PDF-Compressor-1.0.1-Windows-x64.zip

Архив перезаписывается на месте. --org позволяет указать другую папку с Python
(структура как у python.org: DLLs\\ и tcl\\).
"""
import argparse
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile

TK_FILES = ("_tkinter.pyd", "tcl86t.dll", "tk86t.dll")


def main():
    try:  # консоль Windows на серверах GitHub не в UTF-8 — иначе русский текст роняет скрипт
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("zip", help="архив Windows-сборки (будет перезаписан)")
    ap.add_argument("--org", default=sys.base_prefix,
                    help="папка Python с python.org (по умолчанию — текущий Python)")
    ap.add_argument("--no-check", action="store_true", help="не проверять запуск окна")
    a = ap.parse_args()

    org = os.path.abspath(a.org)
    for f in TK_FILES:
        if not os.path.isfile(os.path.join(org, "DLLs", f)):
            sys.exit(f"В {org}\\DLLs нет {f} — нужен Python 3.12 с python.org с Tcl/Tk.")
    if not os.path.isdir(os.path.join(org, "tcl", "tcl8.6")):
        sys.exit(f"В {org} нет папки tcl\\tcl8.6")

    arc = os.path.abspath(a.zip)
    with tempfile.TemporaryDirectory() as tmp:
        with zipfile.ZipFile(arc) as z:
            z.extractall(tmp)
        tops = [d for d in os.listdir(tmp) if os.path.isdir(os.path.join(tmp, d))]
        if len(tops) != 1:
            sys.exit("Неожиданная структура архива")
        bundle = os.path.join(tmp, tops[0])
        rt = os.path.join(bundle, "runtime")

        # 1. убираем Tcl/Tk из conda-forge
        for f in ("tcl86t.dll", "tk86t.dll"):
            p = os.path.join(rt, "Library", "bin", f)
            if os.path.exists(p):
                os.remove(p)
        for d in ("tcl8.6", "tk8.6"):
            shutil.rmtree(os.path.join(rt, "Library", "lib", d), ignore_errors=True)

        # 2. кладём Tcl/Tk из python.org (там, где их ищет _tkinter: DLLs\ и tcl\)
        for f in TK_FILES:
            shutil.copy2(os.path.join(org, "DLLs", f), os.path.join(rt, "DLLs", f))
        shutil.rmtree(os.path.join(rt, "tcl"), ignore_errors=True)
        shutil.copytree(os.path.join(org, "tcl"), os.path.join(rt, "tcl"))

        # 3. проверка: окно Tk открывается встроенным Python сборки
        if not a.no_check:
            code = ("import tkinter; r = tkinter.Tk(); r.update(); "
                    "print('Tk', r.tk.call('info', 'patchlevel')); r.destroy()")
            r = subprocess.run([os.path.join(rt, "python.exe"), "-E", "-s", "-X",
                                "faulthandler", "-c", code],
                               capture_output=True, text=True, timeout=120)
            print((r.stdout + r.stderr).strip())
            if r.returncode != 0:
                sys.exit(f"Проверка Tk не прошла, код {r.returncode}")

        # 4. перепаковываем
        tmp_arc = arc + ".tmp"
        with zipfile.ZipFile(tmp_arc, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
            for root, dirs, files in os.walk(bundle):
                dirs.sort()
                for f in sorted(files):
                    p = os.path.join(root, f)
                    z.write(p, os.path.relpath(p, tmp))
        os.replace(tmp_arc, arc)
    print(f"Готово: в {os.path.basename(arc)} теперь Tcl/Tk из {org}")


if __name__ == "__main__":
    main()
