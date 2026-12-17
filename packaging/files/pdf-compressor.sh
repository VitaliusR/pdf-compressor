#!/bin/sh
# Запуск программы «Сжатие PDF» (Linux). Установка не нужна.
DIR=$(cd "$(dirname "$0")" && pwd)
PY="$DIR/runtime/bin/python3.12"
if [ ! -x "$PY" ]; then
    chmod +x "$PY" 2>/dev/null
fi
if [ ! -x "$PY" ]; then
    echo "Не удаётся запустить $PY"
    echo "Скопируйте папку программы в домашний каталог и повторите."
    exit 1
fi
unset PYTHONHOME PYTHONPATH
exec "$PY" -E -s "$DIR/app/pdf_compressor.py" "$@"
