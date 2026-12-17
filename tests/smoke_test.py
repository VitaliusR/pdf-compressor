# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Проверка готовой сборки: запускается встроенным Python из папки runtime.

    Windows:  runtime\\python.exe -E -s tests\\smoke_test.py <папка_сборки>\\app [--gui | --gui-only]
    Linux:    runtime/bin/python3.12 -E -s tests/smoke_test.py <папка_сборки>/app [--gui | --gui-only]

Создаёт несколько «тяжёлых» PDF, сжимает их до лимита и проверяет:
каждый результат не больше лимита, все страницы на месте, файлы открываются.
С --gui дополнительно открывает и закрывает окно программы.
С --gui-soft то же, но сбой окна — только предупреждение: на Windows-серверах GitHub
нет настоящего рабочего стола, и Tk там падает, хотя на обычных Windows 10/11 работает.
"""
import os
import random
import sys
import tempfile
import time

try:  # вывод в консоль/лог CI на Windows может быть не в UTF-8
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

APP = os.path.abspath(sys.argv[1])
sys.path.insert(0, APP)
import pdf_compressor as pc  # noqa: E402

pymupdf = pc.pymupdf
MB = pc.MB
failures = []


def check(cond, msg, soft=False):
    """soft=True: при ошибке только предупреждение (для окна на серверах GitHub,
    где нет настоящего рабочего стола), проверка не проваливается."""
    if cond:
        print("  ok   " + msg, flush=True)
    elif soft:
        print("  WARN " + msg, flush=True)
        if os.environ.get("GITHUB_ACTIONS"):
            print(f"::warning::{msg}", flush=True)
    else:
        print("  FAIL " + msg, flush=True)
        failures.append(msg)


def noise_jpeg(w, h, seed, quality=90):
    rnd = random.Random(seed)
    # «фотография»: плавный градиент + шум, чтобы JPEG был тяжёлым, но реалистичным
    row = bytearray()
    for x in range(w):
        row += bytes(((x * 255 // w), (128 + (x % 64)), (255 - x * 255 // w)))
    data = bytearray()
    for y in range(h):
        noise = bytes(rnd.getrandbits(8) for _ in range(64))
        line = bytearray(row)
        for i in range(0, len(line), 7):
            line[i] = (line[i] + noise[i % 64]) & 255
        data += line
    pix = pymupdf.Pixmap(pymupdf.csRGB, w, h, bytes(data), False)
    return pix.tobytes("jpeg", jpg_quality=quality)


def make_scans(path, pages, unique=False, size=(1240, 1754)):
    doc = pymupdf.open()
    imgs = [] if unique else [noise_jpeg(*size, s) for s in range(3)]
    for i in range(pages):
        p = doc.new_page(width=595, height=842)
        img = noise_jpeg(*size, 100 + i) if unique else imgs[i % 3]
        p.insert_image(p.rect, stream=img)
        p.insert_text((50, 50), f"Страница {i + 1}", fontsize=20)
    doc.save(path)


def make_vector(path, pages):
    doc = pymupdf.open()
    rnd = random.Random(7)
    for _ in range(pages):
        p = doc.new_page(width=1191, height=842)
        sh = p.new_shape()
        for _ in range(20000):
            x, y = rnd.uniform(0, 1191), rnd.uniform(0, 842)
            sh.draw_line((x, y), (x + rnd.uniform(-40, 40), y + rnd.uniform(-40, 40)))
        sh.finish(width=0.3)
        sh.commit()
    doc.save(path, deflate=True)


def make_small(path):
    doc = pymupdf.open()
    doc.new_page().insert_text((50, 50), "Маленький файл", fontsize=14)
    doc.save(path)


def run_case(name, path, target_mb, split=False, min_parts=1):
    t0 = time.time()
    out_dir = os.path.join(os.path.dirname(path), "out")
    with pymupdf.open(path) as doc:
        pages = doc.page_count
    src_size = os.path.getsize(path)
    target = int(target_mb * MB)
    try:
        dsts, _, res = pc.compress_file(path, target, out_dir, split=split)
    except pc.CompressError as e:
        check(False, f"{name}: ошибка сжатия: {e}")
        return
    total_pages = 0
    for d in dsts:
        size = os.path.getsize(d)
        with pymupdf.open(d) as doc:
            total_pages += doc.page_count
            doc[0].get_pixmap(dpi=20)
        check(size <= target, f"{name}: {os.path.basename(d)} = {size} байт <= {target}")
    check(total_pages == pages, f"{name}: страниц {total_pages} из {pages}")
    check(len(dsts) >= min_parts, f"{name}: файлов {len(dsts)} (нужно не меньше {min_parts})")
    print(f"       {src_size / MB:.1f} МБ -> {len(dsts)} файл(ов), {res.parts[0].level_desc}, "
          f"{time.time() - t0:.0f} с", flush=True)


# Проверка окна — в отдельных процессах: если Tk упадёт «намертво» (без Python-ошибки),
# мы увидим код завершения и стек вызовов (faulthandler), а не просто тишину.
GUI_STEPS = [
    ("Tk запускается",
     "import tkinter as tk; r = tk.Tk(); r.update(); "
     "print('Tk', r.tk.call('info', 'patchlevel')); r.destroy()"),
    ("оформление ttk работает",
     "import tkinter as tk; from tkinter import ttk; r = tk.Tk(); s = ttk.Style(r); "
     "print('тема:', s.theme_use()); ttk.Button(r, text='x').pack(); "
     "ttk.Spinbox(r).pack(); r.update(); r.destroy()"),
    ("окно программы открывается",
     "import sys; sys.path.insert(0, APP); import pdf_compressor as pc; "
     "import tkinter as tk; r = tk.Tk(); a = pc.App(r, []); r.update(); "
     "print('кнопка:', a.btn_go.winfo_exists()); r.destroy()"),
]


def gui_check(soft=False):
    import subprocess
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
    for title, code in GUI_STEPS:
        code = f"APP = {APP!r}\n" + code.replace("; ", "\n")
        try:
            r = subprocess.run([sys.executable, "-s", "-X", "faulthandler", "-c", code],
                               capture_output=True, text=True, encoding="utf-8",
                               errors="replace", timeout=120, env=env)
            rc, out = r.returncode, (r.stdout + r.stderr).strip()
        except subprocess.TimeoutExpired:
            rc, out = "зависание (120 с)", ""
        info = f"код {rc}" + (f" (0x{rc & 0xFFFFFFFF:08X})" if isinstance(rc, int) and rc else "")
        check(rc == 0, f"{title}: {info}", soft=soft)
        for line in out.splitlines()[-25:]:
            print("       | " + line, flush=True)


def main():
    print("PyMuPDF", pymupdf.VersionBind, "| Python", sys.version.split()[0], "|", sys.platform)
    soft = "--gui-soft" in sys.argv
    if "--gui-only" in sys.argv:
        gui_check(soft)
        print("\nИТОГ:", "ВСЁ В ПОРЯДКЕ" if not failures else f"ОШИБОК: {len(failures)}")
        sys.exit(1 if failures else 0)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        p1 = os.path.join(tmp, "scans.pdf")
        make_scans(p1, 12)
        run_case("сканы", p1, 2)
        p2 = os.path.join(tmp, "vector.pdf")
        make_vector(p2, 8)
        run_case("чертежи", p2, 1)
        p3 = os.path.join(tmp, "small.pdf")
        make_small(p3)
        run_case("маленький", p3, 2)
        p4 = os.path.join(tmp, "long.pdf")
        make_scans(p4, 30, unique=True, size=(1000, 1414))
        run_case("длинный с разделением", p4, 1, split=True, min_parts=2)
        p5 = os.path.join(tmp, "not_pdf.pdf")
        with open(p5, "wb") as f:
            f.write(b"not a pdf" * 100)
        try:
            pc.compress_file(p5, 2 * MB, tmp)
            check(False, "битый файл должен давать понятную ошибку")
        except pc.CompressError as e:
            check(True, f"битый файл: {e}")
    if "--gui" in sys.argv or soft:
        gui_check(soft)
    print("\nИТОГ:", "ВСЁ В ПОРЯДКЕ" if not failures else f"ОШИБОК: {len(failures)}")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
