#!/bin/sh
# Добавляет «Сжатие PDF» в меню приложений текущего пользователя (без прав root).
DIR=$(cd "$(dirname "$0")" && pwd)
APPS="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
mkdir -p "$APPS" || exit 1
F="$APPS/pdf-compressor.desktop"
cat > "$F" <<DESK
[Desktop Entry]
Type=Application
Name=Сжатие PDF
Comment=Сжать PDF до заданного размера (без интернета)
Exec="$DIR/pdf-compressor.sh" %F
Icon=$DIR/app/icon.png
Terminal=false
Categories=Office;Utility;
MimeType=application/pdf;
DESK
chmod +x "$F"
if [ -d "$HOME/Desktop" ] || [ -d "$HOME/Рабочий стол" ]; then
    for D in "$HOME/Desktop" "$HOME/Рабочий стол"; do
        [ -d "$D" ] && cp "$F" "$D/" && chmod +x "$D/pdf-compressor.desktop"
    done
fi
echo "Готово: ярлык «Сжатие PDF» добавлен в меню приложений (и на рабочий стол)."
