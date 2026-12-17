# Сторонние компоненты

Готовые сборки (архивы в разделе Releases) содержат, кроме кода программы,
следующие компоненты. Их лицензии лежат внутри сборки, в папке `runtime`.

| Компонент | Версия | Лицензия | Откуда |
|---|---|---|---|
| PyMuPDF и MuPDF | 1.26.0 / 1.26.x | GNU AGPL-3.0 (или коммерческая лицензия Artifex) | PyPI, Artifex Software |
| Python | 3.12 | PSF License | conda-forge |
| Tcl/Tk | 8.6 | лицензия Tcl/Tk (BSD-подобная) | Windows: официальный Python с python.org; Linux: conda-forge |
| OpenSSL, zlib, bzip2, xz, libffi, SQLite, expat | — | свободные лицензии (Apache-2.0, zlib, BSD, public domain и др.) | conda-forge |
| Только Linux: libX11, libXft, libXrender, fontconfig, freetype, libpng | — | MIT / FreeType License / libpng | conda-forge |
| Только Linux: шрифт DejaVu Sans | 2.37 | свободная лицензия Bitstream Vera / DejaVu | conda-forge |
| Только Windows: Microsoft Visual C++ / UCRT Runtime | 14.x | распространяемые компоненты Microsoft | conda-forge |

Из-за PyMuPDF программа целиком распространяется под **GNU AGPL-3.0**
(см. файл `LICENSE`). Для пользователей это значит одно: программой можно
свободно пользоваться, копировать и изменять её. Тот, кто распространяет
изменённую версию, обязан открыть её исходный код на тех же условиях.
