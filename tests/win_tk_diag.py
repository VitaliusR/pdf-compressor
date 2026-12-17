# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Диагностика загрузки Tcl/Tk на Windows (для GitHub Actions).
Каждая загрузка — в отдельном процессе: если она «роняет» процесс, видно, какая именно.

    runtime\\python.exe -E -s tests\\win_tk_diag.py <папка_сборки>\\app
"""
import os
import platform
import subprocess
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

APP = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else ""
RT = os.path.dirname(sys.executable)
LIBBIN = os.path.join(RT, "Library", "bin")

LIST_MODULES = r'''
import ctypes
from ctypes import wintypes
k32 = ctypes.WinDLL("kernel32"); psapi = ctypes.WinDLL("psapi")
k32.GetCurrentProcess.restype = wintypes.HANDLE
psapi.EnumProcessModules.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.HMODULE),
                                     wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
psapi.GetModuleFileNameExW.argtypes = [wintypes.HANDLE, wintypes.HMODULE, wintypes.LPWSTR,
                                       wintypes.DWORD]
h = k32.GetCurrentProcess()
arr = (wintypes.HMODULE * 2048)(); need = wintypes.DWORD()
psapi.EnumProcessModules(h, arr, ctypes.sizeof(arr), ctypes.byref(need))
buf = ctypes.create_unicode_buffer(2048)
for i in range(need.value // ctypes.sizeof(wintypes.HMODULE)):
    psapi.GetModuleFileNameExW(h, arr[i], buf, 2048)
    p = buf.value
    low = p.lower()
    if ("\\windows\\system32\\" not in low and "\\windows\\winsxs\\" not in low) or any(
            k in low for k in ("vcruntime", "ucrtbase", "msvcp", "zlib", "tcl", "tk86")):
        print("   модуль:", p)
'''


def step(title, code):
    print(f"\n--- {title}", flush=True)
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    r = subprocess.run([sys.executable, "-s", "-X", "faulthandler", "-c", code],
                       capture_output=True, text=True, encoding="utf-8", errors="replace",
                       env=env, timeout=120)
    out = (r.stdout + r.stderr).strip()
    rc = r.returncode
    print(f"код завершения: {rc}" + (f" (0x{rc & 0xFFFFFFFF:08X})" if rc else " — OK"))
    for line in out.splitlines()[-40:]:
        print("   " + line)
    return rc == 0


def load(dll):
    return (f"import os, ctypes\nos.add_dll_directory({LIBBIN!r})\n"
            f"ctypes.WinDLL(os.path.join({LIBBIN!r}, {dll!r}))\nprint('загружено', {dll!r})\n"
            + LIST_MODULES)


def main():
    print("ОС:", platform.platform(), "|", platform.version())
    print("Python:", sys.version)
    print("runtime:", RT)

    print("\nКонкурирующие DLL в PATH и системных папках:")
    names = ("zlib1.dll", "tcl86t.dll", "tk86t.dll", "vcruntime140.dll", "ucrtbase.dll")
    dirs = os.environ.get("PATH", "").split(os.pathsep)
    dirs += [os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32")]
    for d in dirs:
        for n in names:
            p = os.path.join(d, n)
            if d and os.path.isfile(p):
                print("  ", p)

    step("1. zlib1.dll из сборки", load("zlib1.dll"))
    step("2. tcl86t.dll из сборки", load("tcl86t.dll"))
    step("3. tk86t.dll из сборки", load("tk86t.dll"))
    step("4. import _tkinter (как в обычном Python)", "import _tkinter\nprint('ok')\n"
         + LIST_MODULES)
    if APP:
        step("5. import _tkinter после подготовки программы",
             f"import sys\nsys.path.insert(0, {APP!r})\nimport pdf_compressor\n"
             "import _tkinter\nprint('ok')\n" + LIST_MODULES)
    return 0


if __name__ == "__main__":
    sys.exit(main())
