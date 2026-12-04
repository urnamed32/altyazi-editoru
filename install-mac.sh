#!/bin/sh
# Altyazı Editörü - Mac kurulumu (Apple Silicon: M1/M2/M3/M4)
# Kullanım (Terminal'e yapıştır):
#   curl -fsSL https://raw.githubusercontent.com/urnamed32/altyazi-editoru/main/install-mac.sh | sh
set -e
REPO="urnamed32/altyazi-editoru"
ASSET="AltyaziEditoru-mac-arm64.zip"
APP="AltyaziEditoru.app"

echo ""
echo "=== Altyazı Editörü kuruluyor ==="

if [ "$(uname -m)" != "arm64" ]; then
  echo "Bu Mac Intel işlemcili görünüyor; bu sürüm yalnızca M1/M2/M3/M4 Mac'lerde çalışır."
  exit 1
fi

TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT

echo "İndiriliyor..."
curl -fL --progress-bar -o "$TMP/paket.zip" "https://github.com/$REPO/releases/latest/download/$ASSET"

echo "Açılıyor..."
ditto -x -k "$TMP/paket.zip" "$TMP"

DEST="/Applications"
if [ ! -w "$DEST" ]; then
  DEST="$HOME/Applications"
  mkdir -p "$DEST"
fi

# Program açıksa kapat, eskisini kaldır, yenisini koy
osascript -e 'quit app "AltyaziEditoru"' >/dev/null 2>&1 || true
rm -rf "$DEST/$APP"
mv "$TMP/$APP" "$DEST/$APP"

# İnternetten indirilen uygulamalar için Mac'in "doğrulanamadı" uyarısını kaldır
xattr -dr com.apple.quarantine "$DEST/$APP" 2>/dev/null || true

echo ""
echo "Kuruldu: $DEST/$APP"
echo "Program açılıyor. Sonraki güncellemeler otomatik gelecek."
open "$DEST/$APP"
