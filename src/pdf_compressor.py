#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Сжатие PDF — офлайн-программа, которая уменьшает PDF так, чтобы результат
гарантированно уложился в заданный размер (по умолчанию 2 МБ).

Порядок сжатия (от лучшего качества к худшему, берётся первый подходящий):
  1. Без потери качества: очистка, сжатие потоков, урезка шрифтов.
  2. Пересжатие картинок внутри PDF (текст и векторная графика не трогаются).
     Подбирается максимально возможное разрешение и качество.
  3. Если и этого мало (и это разрешено) — страницы превращаются в картинки.
Результат сохраняется только если он не больше лимита.

Запуск без параметров — графический интерфейс.
Командная строка:  pdf_compressor.py --cli -s 2 файл1.pdf [файл2.pdf ...]
"""

import os
import sys

APP_NAME = "Сжатие PDF"
APP_VERSION = "1.0.0"
MB = 1_000_000            # 1 МБ = 1 000 000 байт (с запасом относительно 1 048 576)
OUT_SUFFIX = "_сжатый"


# ---------------------------------------------------------------------------
# Подготовка окружения портативной сборки (Tcl/Tk, шрифты, DLL)
# ---------------------------------------------------------------------------
def _prepare_runtime_env():
    prefix = sys.prefix
    if sys.platform == "win32":
        lib_dirs = [os.path.join(prefix, "Library", "lib"), os.path.join(prefix, "tcl")]
        dll_dir = os.path.join(prefix, "Library", "bin")
        if os.path.isdir(dll_dir):
            os.environ["PATH"] = dll_dir + os.pathsep + os.environ.get("PATH", "")
            try:
                os.add_dll_directory(dll_dir)
            except Exception:
                pass
    else:
        lib_dirs = [os.path.join(prefix, "lib")]
    for base in lib_dirs:
        tcl = os.path.join(base, "tcl8.6")
        tk = os.path.join(base, "tk8.6")
        if "TCL_LIBRARY" not in os.environ and os.path.isfile(os.path.join(tcl, "init.tcl")):
            os.environ["TCL_LIBRARY"] = tcl
        if "TK_LIBRARY" not in os.environ and os.path.isfile(os.path.join(tk, "tk.tcl")):
            os.environ["TK_LIBRARY"] = tk
    if sys.platform != "win32" and "FONTCONFIG_FILE" not in os.environ:
        for f in (os.path.join(prefix, "etc", "fonts", "portable.conf"),
                  "/etc/fonts/fonts.conf",
                  os.path.join(prefix, "etc", "fonts", "fonts.conf")):
            if os.path.isfile(f):
                os.environ["FONTCONFIG_FILE"] = f
                break


_prepare_runtime_env()

import json        # noqa: E402
import queue       # noqa: E402
import threading   # noqa: E402
import time        # noqa: E402
import traceback   # noqa: E402

try:
    import pymupdf
except ImportError:  # старые версии PyMuPDF
    import fitz as pymupdf

try:
    pymupdf.TOOLS.mupdf_display_errors(False)
    pymupdf.TOOLS.mupdf_display_warnings(False)
except Exception:
    pass

_mu = pymupdf.mupdf


# ---------------------------------------------------------------------------
# Движок сжатия
# ---------------------------------------------------------------------------
class CompressError(Exception):
    """Понятная пользователю ошибка."""


class Cancelled(Exception):
    """Пользователь нажал «Отмена»."""


# (dpi, качество JPEG) — строго по убыванию качества и размера.
# Частая сетка: двоичный поиск всё равно делает 4–5 проб, зато лимит
# используется почти полностью.
IMAGE_LADDER = [
    (220, 85), (200, 85), (200, 80), (180, 80), (180, 75), (165, 75), (150, 75),
    (150, 70), (150, 65), (140, 65), (130, 65), (130, 60), (120, 60), (120, 55),
    (110, 55), (110, 50), (100, 50), (95, 47), (90, 45), (85, 42), (80, 40),
    (75, 40), (72, 38), (72, 34), (66, 32), (60, 30), (55, 28), (50, 25),
    (45, 23), (40, 20),
]
GRAY_IMAGE_LADDER = [(100, 50), (85, 42), (72, 38), (60, 30), (50, 25), (40, 20)]

RASTER_LADDER = [
    (150, 75), (150, 70), (140, 65), (130, 65), (130, 60), (120, 60), (120, 55),
    (110, 55), (110, 50), (100, 50), (95, 47), (90, 45), (85, 42), (80, 40),
    (75, 40), (72, 38), (72, 34), (66, 32), (60, 30), (55, 28), (50, 25),
    (45, 23), (40, 20),
]
GRAY_RASTER_LADDER = [(100, 45), (85, 42), (72, 38), (60, 30), (50, 25), (40, 20)]

SPLIT_FLOOR_DPI = 100      # при разделении на части качество не опускаем ниже этого
LOW_QUALITY_DPI = 72       # ниже — предупреждаем о плохой читаемости
RASTER_MAX_SIDE_PX = 7000  # ограничение для огромных страниц (чертежи A0 и т.п.)


def fmt_size(n):
    """Размер в МБ с запятой: 1,94 МБ."""
    if n < 10 * MB:
        s = f"{n / MB:.2f}"
    else:
        s = f"{n / MB:.1f}"
    return s.replace(".", ",") + " МБ"


class Level:
    def __init__(self, kind, dpi=0, quality=0, gray=False):
        self.kind, self.dpi, self.quality, self.gray = kind, dpi, quality, gray

    def describe(self):
        if self.kind == "lossless":
            return "без потери качества"
        g = ", ч/б" if self.gray else ""
        if self.kind == "images":
            return f"картинки {self.dpi} dpi, качество {self.quality}%{g}"
        return f"страницы в картинки {self.dpi} dpi, качество {self.quality}%{g}"


class Part:
    def __init__(self, first, last, data, level_desc, rasterized=False, dpi=0):
        self.first, self.last = first, last          # номера страниц, с 1
        self.data, self.level_desc, self.rasterized = data, level_desc, rasterized
        self.dpi = dpi                               # 0 — картинки не трогали


class Result:
    def __init__(self, parts, unchanged=False, warnings=None, notes=None):
        self.parts = parts
        self.unchanged = unchanged
        self.warnings = warnings or []
        self.notes = notes or []      # хорошие новости (например, «подпись сохранена»)

    @property
    def data(self):
        return self.parts[0].data

    @property
    def level_desc(self):
        return self.parts[0].level_desc

    @property
    def total_size(self):
        return sum(len(p.data) for p in self.parts)


def _save_opts():
    return dict(garbage=4, deflate=True, deflate_images=True, deflate_fonts=True,
                use_objstms=1)


def _open(data):
    try:
        doc = pymupdf.open(stream=data, filetype="pdf")
    except Exception:
        raise CompressError("Не удалось открыть: файл повреждён или это не PDF.")
    if doc.needs_pass:
        raise CompressError("Файл защищён паролем на открытие. Снимите пароль и повторите.")
    if doc.page_count == 0:
        raise CompressError("В файле нет страниц или он повреждён.")
    return doc


def _is_valid(data, page_count):
    try:
        d = pymupdf.open(stream=data, filetype="pdf")
        ok = d.page_count == page_count and not d.needs_pass
        if ok:
            d.load_page(0)
        d.close()
        return ok
    except Exception:
        return False


def _bitonal_icc_to_gray(doc):
    """1-битные картинки с серым ICC-профилем помечаем как DeviceGray (визуально то же
    самое), чтобы MuPDF распознал их как ч/б сканы и сжал CCITT G4."""
    seen = set()
    for pno in range(doc.page_count):
        for img in doc.get_page_images(pno, full=True):
            xref, bpc = img[0], img[4]
            if xref in seen or bpc != 1 or img[5] != "ICCBased":
                continue
            seen.add(xref)
            try:
                t, v = doc.xref_get_key(xref, "ColorSpace")
                if t == "xref":                       # ссылка на объект [/ICCBased N 0 R]
                    v = doc.xref_object(int(v.split()[0]), compressed=True)
                if "/ICCBased" not in v:
                    continue
                icc = int(v.split("/ICCBased")[1].split()[0])
                if doc.xref_get_key(icc, "N")[1] == "1":
                    doc.xref_set_key(xref, "ColorSpace", "/DeviceGray")
            except Exception:
                pass


def _bitonal_options(o, dpi=0):
    o.bitonal_image_recompress_method = _mu.FZ_RECOMPRESS_FAX
    o.bitonal_image_recompress_quality = "50"
    if dpi:
        o.bitonal_image_subsample_method = _mu.FZ_SUBSAMPLE_BICUBIC
        o.bitonal_image_subsample_to = dpi
        o.bitonal_image_subsample_threshold = int(dpi * 1.15) + 1


def _lossless(data):
    doc = _open(data)
    try:
        doc.scrub(attached_files=False, clean_pages=False, embedded_files=False,
                  hidden_text=False, javascript=False, metadata=False, redactions=False,
                  redact_images=0, remove_links=False, reset_fields=False,
                  reset_responses=False, thumbnails=True, xml_metadata=False)
    except Exception:
        pass
    try:
        doc.subset_fonts()
    except Exception:
        pass
    try:  # ч/б картинки -> CCITT G4 без изменения разрешения (без потерь)
        _bitonal_icc_to_gray(doc)
        o = _mu.PdfImageRewriterOptions()
        _bitonal_options(o)
        _mu.pdf_rewrite_images(pymupdf._as_pdf_document(doc), o)
    except Exception:
        pass
    try:
        out = doc.tobytes(**_save_opts())
    except Exception:
        out = doc.tobytes(garbage=3, deflate=True)
    doc.close()
    return out


def _rewrite_images(base, dpi, quality, gray):
    doc = pymupdf.open(stream=base, filetype="pdf")
    if gray:
        doc.recolor(1)
    q = str(quality)
    thr = int(dpi * 1.15) + 1
    o = _mu.PdfImageRewriterOptions()
    for pre in ("color_lossy", "color_lossless", "gray_lossy", "gray_lossless"):
        setattr(o, pre + "_image_recompress_method", _mu.FZ_RECOMPRESS_JPEG)
        setattr(o, pre + "_image_subsample_method", _mu.FZ_SUBSAMPLE_BICUBIC)
        setattr(o, pre + "_image_subsample_to", dpi)
        setattr(o, pre + "_image_subsample_threshold", thr)
        setattr(o, pre + "_image_recompress_quality", q)
    # Ч/б (1 бит) картинки — обычно сканы текста: уменьшаем бережнее цветных
    # (двойное разрешение, но не ниже 120 dpi — дальше текст рассыпается),
    # сжатие CCITT G4 без потерь.
    _bitonal_options(o, max(dpi * 2, 120))
    _mu.pdf_rewrite_images(pymupdf._as_pdf_document(doc), o)
    out = doc.tobytes(**_save_opts())
    doc.close()
    return out


def _rasterize(src, dpi, quality, gray, limit, cancel, progress):
    """Страницы -> JPEG. Возвращает None, как только становится ясно, что не влезет."""
    out = pymupdf.open()
    total = 0
    cs = pymupdf.csGRAY if gray else pymupdf.csRGB
    n = src.page_count
    for i in range(n):
        if cancel is not None and cancel.is_set():
            raise Cancelled()
        page = src.load_page(i)
        r = page.rect
        zoom = dpi / 72.0
        if max(r.width, r.height) * zoom > RASTER_MAX_SIDE_PX:
            zoom = RASTER_MAX_SIDE_PX / max(r.width, r.height)
        pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), colorspace=cs,
                              alpha=False, annots=True)
        jpg = pix.tobytes("jpeg", jpg_quality=quality)
        pix = None
        total += len(jpg)
        if total > limit:
            out.close()
            return None
        newp = out.new_page(width=r.width, height=r.height)
        newp.insert_image(newp.rect, stream=jpg)
        if progress:
            progress((i + 1) / n)
    data = out.tobytes(garbage=3, deflate=True, use_objstms=1)
    out.close()
    return data


def _compress_one(data, target, allow_raster, allow_gray, floor_dpi, rep, cancel, best,
                  probe_first=False, cache=None):
    """Одна попытка уложить документ целиком. Возвращает Part или None.
    probe_first — сначала проверить самый сильный уровень (быстро отсеять безнадёжное).
    cache — словарь для сохранения результатов пересжатия картинок."""
    def check_cancel():
        if cancel is not None and cancel.is_set():
            raise Cancelled()

    src = _open(data)
    pages = src.page_count
    if len(data) <= target and _is_valid(data, pages):
        return Part(1, pages, data, "без изменений")

    def accept(desc, out):
        size = len(out) if out is not None else None
        ok = out is not None and len(out) <= target and _is_valid(out, pages)
        if size is not None:
            best[0] = size if best[0] is None else min(best[0], size)
        rep("attempt", desc, size, ok)
        return ok

    rep("status", "оптимизация без потери качества…")
    rep("progress", None)
    lvl = Level("lossless")
    base = _lossless(data)
    check_cancel()
    if accept(lvl.describe(), base):
        return Part(1, pages, base, lvl.describe())
    if len(base) > len(data):
        base = data

    def search(levels, evaluate):
        """Двоичный поиск первого (лучшего) уровня, который помещается.
        Принимается только реально проверенный результат."""
        lo, hi, found = -1, len(levels), {}
        if probe_first and levels:
            last = len(levels) - 1
            check_cancel()
            out = evaluate(levels[last])
            if not accept(levels[last].describe(), out):
                return None, None
            hi, found[last] = last, out
        while hi - lo > 1:
            mid = (lo + hi) // 2
            check_cancel()
            out = evaluate(levels[mid])
            check_cancel()
            if accept(levels[mid].describe(), out):
                hi, found[mid] = mid, out
            else:
                lo = mid
        return (levels[hi], found[hi]) if hi < len(levels) else (None, None)

    img_levels = [Level("images", d, q) for d, q in IMAGE_LADDER]
    if allow_gray:
        img_levels += [Level("images", d, q, True) for d, q in GRAY_IMAGE_LADDER]
    img_levels = [lv for lv in img_levels if lv.dpi >= floor_dpi]
    if any(src.get_page_images(i) for i in range(pages)):
        def eval_images(lv):
            rep("status", f"пробую {lv.describe()}…")
            rep("progress", None)
            try:
                out = _rewrite_images(base, lv.dpi, lv.quality, lv.gray)
            except Exception:
                return None
            if cache is not None:
                cache[("images", lv.dpi, lv.quality, lv.gray)] = out
            return out
        lv, out = search(img_levels, eval_images)
        if lv is not None:
            return Part(1, pages, out, lv.describe(), dpi=lv.dpi)

    if allow_raster:
        r_levels = [Level("raster", d, q) for d, q in RASTER_LADDER]
        if allow_gray:
            r_levels += [Level("raster", d, q, True) for d, q in GRAY_RASTER_LADDER]
        r_levels = [lv for lv in r_levels if lv.dpi >= floor_dpi]

        def eval_raster(lv):
            rep("status", f"пробую {lv.describe()}…")
            rep("progress", 0.0)
            return _rasterize(src, lv.dpi, lv.quality, lv.gray, target, cancel,
                              lambda f: rep("progress", f))
        lv, out = search(r_levels, eval_raster)
        if lv is not None:
            return Part(1, pages, out, lv.describe(), rasterized=True, dpi=lv.dpi)
    return None


def _extract_pages(src, a, b):
    """Страницы a..b-1 в отдельный PDF (bytes)."""
    d = pymupdf.open()
    d.insert_pdf(src, from_page=a, to_page=b - 1)
    out = d.tobytes(garbage=3, deflate=True)
    d.close()
    return out


def _split(src, data, target, allow_raster, allow_gray, rep, with_prefix, cancel, cache):
    """Разделить документ на минимальное число частей, каждая <= target.
    1) Сжимаем весь документ до «порогового» качества (SPLIT_FLOOR_DPI) — это эталон.
    2) Жадно набираем страницы в части, измеряя реальный размер кусков эталона.
    3) Каждую часть сжимаем заново из оригинала с наилучшим качеством, которое влезает."""
    pages = src.page_count
    floor = SPLIT_FLOOR_DPI

    def check_cancel():
        if cancel is not None and cancel.is_set():
            raise Cancelled()

    rep("status", "Разделение: оцениваю размер страниц…")
    rep("progress", None)
    ref = _lossless(data)
    if any(src.get_page_images(i) for i in range(pages)):
        d, q = [lv for lv in IMAGE_LADDER if lv[0] >= floor][-1]
        r2 = cache.get(("images", d, q, False))
        if r2 is None:
            try:
                r2 = _rewrite_images(ref, d, q, False)
            except Exception:
                r2 = None
        if r2 is not None and len(r2) < len(ref):
            ref = r2
    check_cancel()
    ref_doc = pymupdf.open(stream=ref, filetype="pdf")
    budget = int(target * 0.95)

    def fits(a, b):
        check_cancel()
        return len(_extract_pages(ref_doc, a, b)) <= budget

    chunks = []
    a = 0
    est = max(1, int(pages * budget / max(len(ref), 1)))
    while a < pages:
        if fits(a, pages):
            chunks.append((a, pages))
            break
        lo, hi = a + 1, pages            # lo — «влезает» (или одна страница), hi — нет
        probe = min(pages - 1, a + est)
        while probe > lo:
            if fits(a, probe):
                lo = probe
                probe = min(hi - 1, a + (probe - a) * 2)
            else:
                hi = probe
                break
        while hi - lo > 1:
            mid = (lo + hi) // 2
            if fits(a, mid):
                lo = mid
            else:
                hi = mid
        chunks.append((a, lo))
        a = lo
    ref_doc.close()

    parts = []

    def compress_range(a, b, title):
        check_cancel()
        sub = _extract_pages(src, a, b)
        label = f"стр. {a + 1}–{b}" if b - a > 1 else f"стр. {a + 1}"
        rep("attempt", f"── {title}: {label}", None, False)
        p = _compress_one(sub, target, allow_raster, allow_gray, floor if b - a > 1 else 0,
                          with_prefix(f"{title.capitalize()}, {label}: "), cancel, [None])
        if p is not None:
            p.first, p.last = a + 1, b
            parts.append(p)
            return
        if b - a == 1:
            raise CompressError(f"Страница {a + 1} не помещается в {fmt_size(target)} "
                                "даже при минимальном качестве.")
        mid = (a + b) // 2
        compress_range(a, mid, "доп. часть")
        compress_range(mid, b, "доп. часть")

    for i, (a, b) in enumerate(chunks):
        compress_range(a, b, f"часть {i + 1} из {len(chunks)}")
    return parts


def compress(data, target, allow_raster=True, allow_gray=False, split=False,
             report=None, cancel=None):
    """
    Сжать PDF (bytes) так, чтобы результат был <= target байт.
    split=True — если без сильной потери качества не получается, разделить
    на несколько файлов, каждый <= target.
    report(event, *args) — события для интерфейса:
        ("status", text), ("progress", fraction|None), ("attempt", desc, size|None, ok)
    Возвращает Result или бросает CompressError / Cancelled.
    """
    def rep(*a):
        if report:
            report(*a)

    warnings = []
    src = _open(data)
    pages = src.page_count
    try:
        signed = src.get_sigflags() > 0
    except Exception:
        signed = False

    if len(data) <= target:
        notes = []
        if signed:
            notes.append("файл скопирован байт в байт — встроенная электронная подпись "
                         "осталась действительной")
        return Result([Part(1, pages, data, "без изменений")], unchanged=True, notes=notes)

    if signed:
        warnings.append("электронная подпись внутри PDF после сжатия недействительна — "
                        "сжатый файл нужно подписать заново")

    best = [None]
    floor = SPLIT_FLOOR_DPI if split else 0

    def with_prefix(prefix):
        def r(ev, *a):
            if ev == "status":
                rep(ev, prefix + a[0])
            else:
                rep(ev, *a)
        return r

    cache = {}
    part = _compress_one(data, target, allow_raster, allow_gray, floor,
                         with_prefix(""), cancel, best, probe_first=split, cache=cache)
    if part is not None:
        if part.rasterized:
            warnings.append("страницы превращены в картинки — текст нельзя выделить "
                            "и искать")
        if 0 < part.dpi < LOW_QUALITY_DPI:
            warnings.append("качество сильно снижено — проверьте, читается ли текст. "
                            "Если нет, включите разделение на несколько файлов")
        return Result([part], warnings=warnings)

    if split and pages > 1:
        parts = _split(src, data, target, allow_raster, allow_gray, rep, with_prefix, cancel,
                       cache)
        if any(p.rasterized for p in parts):
            warnings.append("в некоторых частях страницы превращены в картинки — "
                            "текст нельзя выделить и искать")
        if any(0 < p.dpi < LOW_QUALITY_DPI for p in parts):
            warnings.append("в некоторых частях качество сильно снижено — проверьте "
                            "читаемость")
        return Result(parts, warnings=warnings)

    hint = []
    if not allow_raster:
        hint.append("включите «превращать страницы в картинки»")
    if not allow_gray:
        hint.append("разрешите ч/б")
    if not split and pages > 1:
        hint.append("включите разделение на несколько файлов")
    msg = f"Не удалось уложиться в {fmt_size(target)}"
    if best[0] is not None and best[0] > target:
        msg += f" (лучший результат {fmt_size(best[0])})"
    msg += "."
    if hint:
        msg += " Попробуйте: " + ", ".join(hint) + "."
    raise CompressError(msg)


def output_paths(src_path, n_parts=1, out_dir=None):
    folder = out_dir or os.path.dirname(os.path.abspath(src_path))
    stem = os.path.splitext(os.path.basename(src_path))[0]
    if n_parts == 1:
        return [os.path.join(folder, stem + OUT_SUFFIX + ".pdf")]
    return [os.path.join(folder, f"{stem}{OUT_SUFFIX}_часть{i}_из_{n_parts}.pdf")
            for i in range(1, n_parts + 1)]


def compress_file(src_path, target, out_dir=None, allow_raster=True, allow_gray=False,
                  split=False, report=None, cancel=None):
    """Сжать файл на диске. Возвращает (список_путей, исходный_размер, Result)."""
    try:
        with open(src_path, "rb") as f:
            data = f.read()
    except OSError as e:
        raise CompressError(f"Не удалось прочитать файл: {e.strerror or e}")
    res = compress(data, target, allow_raster, allow_gray, split, report, cancel)
    for sig in _detached_signatures(src_path):
        name = os.path.basename(sig)
        if res.unchanged:
            res.notes.append(f"файл подписи «{name}» подходит и к копии (PDF не изменялся)")
        else:
            res.warnings.append(f"рядом лежит файл подписи «{name}» — к сжатому PDF он "
                                "не подойдёт, сжатый файл нужно подписать заново")
    for p in res.parts:  # страховка, сюда попадать не должны
        if len(p.data) > target:
            raise CompressError("Внутренняя ошибка: результат больше лимита, файл не сохранён.")
    dsts = output_paths(src_path, len(res.parts), out_dir)
    try:
        os.makedirs(os.path.dirname(dsts[0]), exist_ok=True)
    except OSError as e:
        raise CompressError(f"Не удалось создать папку для результата: {e.strerror or e}")
    written = []
    try:
        for dst, part in zip(dsts, res.parts):
            tmp = dst + ".tmp"
            try:
                with open(tmp, "wb") as f:
                    f.write(part.data)
                os.replace(tmp, dst)
            except PermissionError:
                _silent_remove(tmp)
                raise CompressError(f"Нет доступа к «{dst}». Возможно, файл открыт в другой "
                                    "программе или папка защищена от записи — выберите "
                                    "другую папку.")
            except OSError as e:
                _silent_remove(tmp)
                raise CompressError(f"Не удалось сохранить результат: {e.strerror or e}")
            written.append(dst)
            if os.path.getsize(dst) > target:
                raise CompressError("Сохранённый файл оказался больше лимита и удалён.")
    except CompressError:
        for w in written:
            _silent_remove(w)
        raise
    return dsts, len(data), res


def _detached_signatures(src_path):
    """Отдельные файлы подписи рядом с PDF: док.pdf.sig, док.sig, .p7s, .sgn."""
    folder = os.path.dirname(os.path.abspath(src_path))
    base = os.path.basename(src_path)
    stem = os.path.splitext(base)[0]
    wanted = {(n + e).lower() for n in (base, stem) for e in (".sig", ".p7s", ".sgn")}
    try:
        return sorted(os.path.join(folder, f) for f in os.listdir(folder)
                      if f.lower() in wanted)
    except OSError:
        return []


def _silent_remove(p):
    try:
        os.remove(p)
    except OSError:
        pass


# ---------------------------------------------------------------------------
# Настройки
# ---------------------------------------------------------------------------
def _settings_path():
    if sys.platform == "win32":
        base = os.environ.get("APPDATA") or os.path.expanduser("~")
        return os.path.join(base, "PDF-Compressor", "settings.json")
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    return os.path.join(base, "pdf-compressor", "settings.json")


DEFAULT_SETTINGS = {"target_mb": 2.0, "allow_raster": True, "allow_gray": False,
                    "split": False, "out_mode": "same", "out_dir": "", "last_dir": ""}


def load_settings():
    s = dict(DEFAULT_SETTINGS)
    try:
        with open(_settings_path(), "r", encoding="utf-8") as f:
            s.update({k: v for k, v in json.load(f).items() if k in DEFAULT_SETTINGS})
    except Exception:
        pass
    return s


def save_settings(s):
    try:
        p = _settings_path()
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8") as f:
            json.dump(s, f, ensure_ascii=False, indent=1)
    except Exception:
        pass


def _log_crash(text):
    try:
        p = os.path.join(os.path.dirname(_settings_path()), "error.log")
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + text + "\n")
    except Exception:
        pass


def parse_mb(text):
    try:
        v = float(str(text).strip().replace(",", ".").replace(" ", ""))
    except ValueError:
        return None
    if not (0.05 <= v <= 10000):
        return None
    return v


# ---------------------------------------------------------------------------
# Графический интерфейс
# ---------------------------------------------------------------------------
class App:
    def __init__(self, root, initial_files):
        import tkinter as tk
        from tkinter import ttk
        self.tk, self.ttk = tk, ttk
        self.root = root
        self.settings = load_settings()
        self.files = []
        self.q = queue.Queue()
        self.cancel_event = threading.Event()
        self.worker = None
        self.last_out_dir = None
        self.file_index = 0
        self.file_total = 0

        root.title(f"{APP_NAME} {APP_VERSION}")
        root.minsize(620, 560)
        self._build()
        self.add_files(initial_files)
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        root.after(100, self._poll)

    # ---------- построение окна ----------
    def _build(self):
        tk, ttk = self.tk, self.ttk
        root = self.root
        pad = dict(padx=8, pady=4)
        root.columnconfigure(0, weight=1)
        root.rowconfigure(4, weight=1)

        # 1. Файлы
        ff = ttk.LabelFrame(root, text=" 1. Файлы PDF ")
        ff.grid(row=0, column=0, sticky="nsew", **pad)
        ff.columnconfigure(0, weight=1)
        self.listbox = tk.Listbox(ff, height=6, selectmode="extended", activestyle="none")
        self.listbox.grid(row=0, column=0, sticky="nsew", padx=(6, 0), pady=6)
        sb = ttk.Scrollbar(ff, orient="vertical", command=self.listbox.yview)
        sb.grid(row=0, column=1, sticky="ns", pady=6)
        self.listbox.configure(yscrollcommand=sb.set)
        bf = ttk.Frame(ff)
        bf.grid(row=0, column=2, sticky="n", padx=6, pady=6)
        self.btn_add = ttk.Button(bf, text="Добавить…", command=self.on_add)
        self.btn_add.pack(fill="x")
        self.btn_remove = ttk.Button(bf, text="Убрать", command=self.on_remove)
        self.btn_remove.pack(fill="x", pady=(4, 0))
        self.btn_clear = ttk.Button(bf, text="Очистить", command=self.on_clear)
        self.btn_clear.pack(fill="x", pady=(4, 0))
        self.listbox.bind("<Delete>", lambda e: self.on_remove())

        # 2. Настройки
        sf = ttk.LabelFrame(root, text=" 2. Настройки ")
        sf.grid(row=1, column=0, sticky="ew", **pad)
        sf.columnconfigure(1, weight=1)

        row = ttk.Frame(sf)
        row.grid(row=0, column=0, columnspan=3, sticky="w", padx=6, pady=(6, 0))
        ttk.Label(row, text="Максимальный размер файла:").pack(side="left")
        self.var_mb = tk.StringVar(value=self._fmt_mb(self.settings["target_mb"]))
        self.spin = ttk.Spinbox(row, from_=0.1, to=1000, increment=0.5, width=8,
                                textvariable=self.var_mb, justify="center")
        self.spin.pack(side="left", padx=6)
        ttk.Label(row, text="МБ").pack(side="left")
        ttk.Label(sf, text="Считается с запасом: 1 МБ = 1 000 000 байт, поэтому файл точно "
                           "пройдёт любую проверку размера.",
                  foreground="#666").grid(row=1, column=0, columnspan=3, sticky="w",
                                          padx=6, pady=(0, 4))

        self.var_raster = tk.BooleanVar(value=bool(self.settings["allow_raster"]))
        self.chk_raster = ttk.Checkbutton(
            sf, variable=self.var_raster,
            text="Если иначе не получается — превращать страницы в картинки\n"
                 "(текст перестанет выделяться, но файл поместится)")
        self.chk_raster.grid(row=2, column=0, columnspan=3, sticky="w", padx=6, pady=2)
        self.var_gray = tk.BooleanVar(value=bool(self.settings["allow_gray"]))
        self.chk_gray = ttk.Checkbutton(
            sf, variable=self.var_gray,
            text="В крайнем случае можно сделать чёрно-белым")
        self.chk_gray.grid(row=3, column=0, columnspan=3, sticky="w", padx=6, pady=2)
        self.var_split = tk.BooleanVar(value=bool(self.settings["split"]))
        self.chk_split = ttk.Checkbutton(
            sf, variable=self.var_split,
            text="Если без сильной потери качества не помещается — разделить на "
                 "несколько файлов\n(каждый не больше лимита: …_часть1_из_2.pdf, "
                 "…_часть2_из_2.pdf)")
        self.chk_split.grid(row=4, column=0, columnspan=3, sticky="w", padx=6, pady=2)

        ttk.Separator(sf).grid(row=5, column=0, columnspan=3, sticky="ew", padx=6, pady=6)
        self.var_out_mode = tk.StringVar(value=self.settings.get("out_mode", "same"))
        self.var_out_dir = tk.StringVar(value=self.settings.get("out_dir", ""))
        ttk.Label(sf, text="Куда сохранять:").grid(row=6, column=0, sticky="w", padx=6)
        self.rb_same = ttk.Radiobutton(sf, text="рядом с исходным файлом "
                                                f"(имя + «{OUT_SUFFIX}»)",
                                       value="same", variable=self.var_out_mode,
                                       command=self._update_out_state)
        self.rb_same.grid(row=6, column=1, columnspan=2, sticky="w")
        self.rb_dir = ttk.Radiobutton(sf, text="в папку:", value="dir",
                                      variable=self.var_out_mode,
                                      command=self._update_out_state)
        self.rb_dir.grid(row=7, column=1, sticky="w")
        of = ttk.Frame(sf)
        of.grid(row=8, column=1, columnspan=2, sticky="ew", padx=(0, 6), pady=(0, 6))
        of.columnconfigure(0, weight=1)
        self.ent_dir = ttk.Entry(of, textvariable=self.var_out_dir)
        self.ent_dir.grid(row=0, column=0, sticky="ew")
        self.btn_dir = ttk.Button(of, text="Выбрать…", command=self.on_choose_dir)
        self.btn_dir.grid(row=0, column=1, padx=(4, 0))

        # 3. Кнопки
        bf2 = ttk.Frame(root)
        bf2.grid(row=2, column=0, sticky="ew", **pad)
        self.btn_go = ttk.Button(bf2, text="  Сжать  ", command=self.on_start)
        self.btn_go.pack(side="left")
        self.btn_cancel = ttk.Button(bf2, text="Отмена", command=self.on_cancel,
                                     state="disabled")
        self.btn_cancel.pack(side="left", padx=6)
        self.btn_open = ttk.Button(bf2, text="Открыть папку с результатом",
                                   command=self.on_open_dir, state="disabled")
        self.btn_open.pack(side="right")

        # 4. Прогресс
        pf = ttk.Frame(root)
        pf.grid(row=3, column=0, sticky="ew", **pad)
        pf.columnconfigure(0, weight=1)
        self.progress = ttk.Progressbar(pf, mode="determinate", maximum=1000)
        self.progress.grid(row=0, column=0, sticky="ew")
        self.var_status = tk.StringVar(value="Добавьте PDF-файлы и нажмите «Сжать».")
        ttk.Label(pf, textvariable=self.var_status).grid(row=1, column=0, sticky="w",
                                                         pady=(2, 0))

        # 5. Журнал
        lf = ttk.LabelFrame(root, text=" Журнал ")
        lf.grid(row=4, column=0, sticky="nsew", padx=8, pady=(4, 8))
        lf.columnconfigure(0, weight=1)
        lf.rowconfigure(0, weight=1)
        self.log = tk.Text(lf, height=10, wrap="word", state="disabled", relief="flat",
                           borderwidth=0, highlightthickness=0, font="TkDefaultFont",
                           padx=4, pady=2)
        self.log.grid(row=0, column=0, sticky="nsew", padx=(6, 0), pady=6)
        lsb = ttk.Scrollbar(lf, orient="vertical", command=self.log.yview)
        lsb.grid(row=0, column=1, sticky="ns", pady=6)
        self.log.configure(yscrollcommand=lsb.set)
        self.log.tag_configure("ok", foreground="#1a7f37")
        self.log.tag_configure("err", foreground="#c62828")
        self.log.tag_configure("warn", foreground="#a15c00")
        self.log.tag_configure("dim", foreground="#777777")
        self.log.tag_configure("bold", font=self._bold_font())

        self._update_out_state()

    def _bold_font(self):
        from tkinter import font as tkfont
        f = tkfont.nametofont("TkDefaultFont").copy()
        f.configure(weight="bold")
        return f

    @staticmethod
    def _fmt_mb(v):
        s = f"{float(v):.2f}".rstrip("0").rstrip(".")
        return s.replace(".", ",")

    def _update_out_state(self):
        st = "normal" if self.var_out_mode.get() == "dir" else "disabled"
        self.ent_dir.configure(state=st)
        self.btn_dir.configure(state=st)

    def _log(self, text, tag=None):
        self.log.configure(state="normal")
        self.log.insert("end", text + "\n", tag or ())
        self.log.see("end")
        self.log.configure(state="disabled")

    # ---------- файлы ----------
    def add_files(self, paths):
        added = 0
        for p in paths:
            p = os.path.abspath(p)
            if os.path.isfile(p) and p.lower().endswith(".pdf") and p not in self.files:
                self.files.append(p)
                self.listbox.insert("end", p)
                added += 1
        if added:
            self.settings["last_dir"] = os.path.dirname(self.files[-1])
        return added

    def on_add(self):
        from tkinter import filedialog
        paths = filedialog.askopenfilenames(
            parent=self.root, title="Выберите PDF-файлы",
            initialdir=self.settings.get("last_dir") or os.path.expanduser("~"),
            filetypes=[("PDF", "*.pdf *.PDF"), ("Все файлы", "*")])
        if paths:
            self.add_files(self.root.tk.splitlist(paths) if isinstance(paths, str) else paths)

    def on_remove(self):
        for i in reversed(self.listbox.curselection()):
            self.listbox.delete(i)
            del self.files[i]

    def on_clear(self):
        self.listbox.delete(0, "end")
        self.files.clear()

    def on_choose_dir(self):
        from tkinter import filedialog
        d = filedialog.askdirectory(parent=self.root, title="Папка для сжатых файлов",
                                    initialdir=self.var_out_dir.get() or
                                    self.settings.get("last_dir") or os.path.expanduser("~"))
        if d:
            self.var_out_dir.set(d)

    def on_open_dir(self):
        d = self.last_out_dir
        if not d or not os.path.isdir(d):
            return
        try:
            if sys.platform == "win32":
                os.startfile(d)  # noqa
            elif sys.platform == "darwin":
                import subprocess
                subprocess.Popen(["open", d])
            else:
                import subprocess
                env = dict(os.environ)
                for k in ("TCL_LIBRARY", "TK_LIBRARY", "FONTCONFIG_FILE", "LD_LIBRARY_PATH",
                          "PYTHONHOME", "PYTHONPATH"):
                    env.pop(k, None)
                subprocess.Popen(["xdg-open", d], env=env)
        except Exception as e:
            from tkinter import messagebox
            messagebox.showinfo(APP_NAME, f"Результаты сохранены в папке:\n{d}\n\n({e})")

    # ---------- запуск ----------
    def _set_busy(self, busy):
        st = "disabled" if busy else "normal"
        for w in (self.btn_add, self.btn_remove, self.btn_clear, self.btn_go, self.spin,
                  self.chk_raster, self.chk_gray, self.chk_split, self.rb_same,
                  self.rb_dir):
            w.configure(state=st)
        self.btn_cancel.configure(state="normal" if busy else "disabled")
        if busy:
            self.ent_dir.configure(state="disabled")
            self.btn_dir.configure(state="disabled")
        else:
            self._update_out_state()

    def on_start(self):
        from tkinter import messagebox
        if not self.files:
            messagebox.showwarning(APP_NAME, "Сначала добавьте PDF-файлы (кнопка «Добавить…»).")
            return
        mb = parse_mb(self.var_mb.get())
        if mb is None:
            messagebox.showwarning(APP_NAME, "Укажите размер в мегабайтах, например 2 или 1,5.")
            return
        out_dir = None
        if self.var_out_mode.get() == "dir":
            out_dir = self.var_out_dir.get().strip()
            if not out_dir:
                messagebox.showwarning(APP_NAME, "Выберите папку для сохранения.")
                return
            try:
                os.makedirs(out_dir, exist_ok=True)
            except OSError as e:
                messagebox.showerror(APP_NAME, f"Не удалось создать папку:\n{e}")
                return
        self.settings.update(target_mb=mb, allow_raster=self.var_raster.get(),
                             allow_gray=self.var_gray.get(), split=self.var_split.get(),
                             out_mode=self.var_out_mode.get(),
                             out_dir=self.var_out_dir.get())
        save_settings(self.settings)
        self.var_mb.set(self._fmt_mb(mb))

        self.cancel_event.clear()
        self._set_busy(True)
        self.btn_open.configure(state="disabled")
        self.last_out_dir = None
        self._log(f"Сжатие до {self._fmt_mb(mb)} МБ, файлов: {len(self.files)}", "bold")
        args = (list(self.files), int(mb * MB), out_dir, self.var_raster.get(),
                self.var_gray.get(), self.var_split.get())
        self.worker = threading.Thread(target=self._work, args=args, daemon=True)
        self.worker.start()

    def on_cancel(self):
        self.cancel_event.set()
        self.var_status.set("Отмена… дождитесь завершения текущего шага.")
        self.btn_cancel.configure(state="disabled")

    def on_close(self):
        if self.worker and self.worker.is_alive():
            from tkinter import messagebox
            if not messagebox.askyesno(APP_NAME, "Идёт сжатие. Прервать и выйти?"):
                return
            self.cancel_event.set()
        self.root.destroy()

    # ---------- фоновая работа ----------
    def _work(self, files, target, out_dir, allow_raster, allow_gray, split):
        ok = fail = 0
        q = self.q
        for i, path in enumerate(files):
            if self.cancel_event.is_set():
                break
            q.put(("file_start", i, len(files), path))
            t0 = time.time()
            try:
                dsts, src_size, res = compress_file(
                    path, target, out_dir, allow_raster, allow_gray, split,
                    report=lambda *a: q.put(("report",) + a), cancel=self.cancel_event)
                q.put(("file_done", path, dsts, src_size, res, time.time() - t0))
                ok += 1
            except Cancelled:
                q.put(("cancelled", path))
                break
            except CompressError as e:
                q.put(("file_fail", path, str(e)))
                fail += 1
            except MemoryError:
                q.put(("file_fail", path, "Недостаточно памяти для обработки этого файла."))
                fail += 1
            except Exception as e:
                _log_crash(f"{path}\n{traceback.format_exc()}")
                q.put(("file_fail", path, f"Непредвиденная ошибка: {e}"))
                fail += 1
        q.put(("all_done", ok, fail, len(files), self.cancel_event.is_set()))

    def _poll(self):
        try:
            while True:
                self._handle(self.q.get_nowait())
        except queue.Empty:
            pass
        self.root.after(80, self._poll)

    def _handle(self, msg):
        kind = msg[0]
        if kind == "file_start":
            _, i, n, path = msg
            self.file_index, self.file_total = i, n
            self._log(f"{os.path.basename(path)}", "bold")
            self._set_progress(0)
        elif kind == "report":
            ev = msg[1]
            if ev == "status":
                pre = f"[{self.file_index + 1}/{self.file_total}] " if self.file_total > 1 else ""
                self.var_status.set(pre + msg[2])
            elif ev == "progress":
                self._set_progress(msg[2])
            elif ev == "attempt":
                desc, size, ok = msg[2], msg[3], msg[4]
                s = fmt_size(size) if size is not None else "больше лимита"
                if desc.startswith("──"):
                    self._log(f"   {desc}", "dim")
                else:
                    self._log(f"   · {desc}: {s}{'  ✓' if ok else ''}", "dim")
        elif kind == "file_done":
            _, path, dsts, src_size, res, dt = msg
            self.last_out_dir = os.path.dirname(dsts[0])
            self._set_progress(1)
            if res.unchanged:
                self._log(f"   ✔ {fmt_size(src_size)} — уже меньше лимита, скопирован без "
                          f"изменений → {os.path.basename(dsts[0])}", "ok")
            elif len(res.parts) == 1:
                self._log(f"   ✔ {fmt_size(src_size)} → {fmt_size(len(res.data))} "
                          f"({res.level_desc}, {dt:.0f} с) → {os.path.basename(dsts[0])}", "ok")
            else:
                self._log(f"   ✔ {fmt_size(src_size)} → {len(res.parts)} файла(ов), каждый "
                          f"в пределах лимита ({dt:.0f} с):", "ok")
                for dst, part in zip(dsts, res.parts):
                    self._log(f"      {os.path.basename(dst)}: стр. {part.first}–{part.last}, "
                              f"{fmt_size(len(part.data))} ({part.level_desc})", "ok")
            for n in res.notes:
                self._log(f"   ✔ {n}", "ok")
            for w in res.warnings:
                self._log(f"   ⚠ {w}", "warn")
        elif kind == "file_fail":
            _, path, err = msg
            self._log(f"   ✖ {err}", "err")
        elif kind == "cancelled":
            self._log("   ✖ Отменено пользователем.", "err")
        elif kind == "all_done":
            _, ok, fail, n, cancelled = msg
            self._set_busy(False)
            self._set_progress(1 if ok else 0)
            if self.last_out_dir:
                self.btn_open.configure(state="normal")
            if cancelled:
                text = f"Остановлено. Готово файлов: {ok} из {n}."
            elif fail:
                text = f"Готово: {ok} из {n}. Не получилось: {fail} (подробности в журнале)."
            else:
                text = f"Готово! Все файлы ({ok}) сжаты и помещаются в лимит."
            self.var_status.set(text)
            self._log(text, "bold")
            self.root.bell()

    def _set_progress(self, frac):
        if frac is None:
            if str(self.progress.cget("mode")) != "indeterminate":
                self.progress.configure(mode="indeterminate")
                self.progress.start(15)
        else:
            if str(self.progress.cget("mode")) != "determinate":
                self.progress.stop()
                self.progress.configure(mode="determinate")
            self.progress["value"] = max(0, min(1, frac)) * 1000


def run_gui(files):
    if sys.platform == "win32":
        try:
            import ctypes
            try:
                ctypes.windll.shcore.SetProcessDpiAwareness(1)
            except Exception:
                ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass
    import tkinter as tk
    from tkinter import ttk
    root = tk.Tk()
    style = ttk.Style(root)
    if sys.platform != "win32" and "clam" in style.theme_names():
        style.theme_use("clam")
    icon = os.path.join(os.path.dirname(os.path.abspath(__file__)), "icon.png")
    if os.path.isfile(icon):
        try:
            root.iconphoto(True, tk.PhotoImage(file=icon))
        except Exception:
            pass
    App(root, files)

    def report_exc(exc, val, tb):
        _log_crash("".join(traceback.format_exception(exc, val, tb)))
        from tkinter import messagebox
        messagebox.showerror(APP_NAME, f"Ошибка: {val}")
    root.report_callback_exception = report_exc
    root.mainloop()


# ---------------------------------------------------------------------------
# Командная строка
# ---------------------------------------------------------------------------
def run_cli(argv):
    import argparse
    ap = argparse.ArgumentParser(prog="pdf_compressor", description=APP_NAME)
    ap.add_argument("--cli", action="store_true", help="работать без окна")
    ap.add_argument("-s", "--size", default="2", help="максимальный размер в МБ (по умолч. 2)")
    ap.add_argument("-o", "--out-dir", default=None, help="папка для результатов")
    ap.add_argument("--no-raster", action="store_true",
                    help="не превращать страницы в картинки")
    ap.add_argument("--gray", action="store_true", help="разрешить ч/б в крайнем случае")
    ap.add_argument("--split", action="store_true",
                    help="если не помещается без сильной потери качества — разделить на части")
    ap.add_argument("files", nargs="+")
    a = ap.parse_args(argv)
    mb = parse_mb(a.size)
    if mb is None:
        print("Неверный размер:", a.size)
        return 2
    if a.out_dir:
        os.makedirs(a.out_dir, exist_ok=True)
    rc = 0
    for p in a.files:
        def rep(ev, *args):
            if ev == "attempt":
                desc, size, ok = args
                if desc.startswith("──"):
                    print(f"   {desc}", flush=True)
                    return
                print(f"   · {desc}: {fmt_size(size) if size is not None else 'больше лимита'}"
                      f"{'  OK' if ok else ''}", flush=True)
        print(os.path.basename(p), flush=True)
        try:
            dsts, src_size, res = compress_file(p, int(mb * MB), a.out_dir, not a.no_raster,
                                                a.gray, a.split, report=rep)
            for dst, part in zip(dsts, res.parts):
                print(f"   OK {fmt_size(src_size)} -> {fmt_size(len(part.data))} "
                      f"(стр. {part.first}-{part.last}, {part.level_desc}) -> {dst}")
            for n in res.notes:
                print("   + " + n)
            for w in res.warnings:
                print("   ! " + w)
        except CompressError as e:
            print("   ОШИБКА:", e)
            rc = 1
    return rc


def main():
    argv = sys.argv[1:]
    if "--cli" in argv or "-h" in argv or "--help" in argv:
        if sys.stdout is None:  # pythonw без консоли
            return 0
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
        return run_cli(argv)
    try:
        run_gui([p for p in argv if not p.startswith("-")])
    except Exception:
        _log_crash(traceback.format_exc())
        raise
    return 0


if __name__ == "__main__":
    sys.exit(main())
