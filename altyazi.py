"""Basit Altyazı Editörü - PySide6 + FFmpeg"""
import os as _os
import sys as _sys
if _sys.platform == "darwin":
    # Mac'te FFmpeg arka ucu bazı sistemlerde ses vermiyor; Apple'ın AVFoundation oynatıcısını kullan
    _os.environ.setdefault("QT_MEDIA_BACKEND", "darwin")
import copy
import json
import os
import re
import shutil
import sys
import tempfile

from PySide6.QtCore import Qt, QUrl, QProcess, QSizeF, QRectF, QThread, Signal
from PySide6.QtGui import QAction, QKeySequence, QColor, QFont, QTextOption
from PySide6.QtMultimedia import QMediaPlayer, QAudioOutput, QMediaDevices
from PySide6.QtMultimediaWidgets import QGraphicsVideoItem
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QPushButton,
    QSlider, QLabel, QFileDialog, QTableWidget, QTableWidgetItem, QHeaderView,
    QPlainTextEdit, QDoubleSpinBox, QSpinBox, QDialog, QFormLayout, QLineEdit,
    QDialogButtonBox, QMessageBox, QColorDialog, QGraphicsView, QGraphicsScene,
    QGraphicsTextItem, QGraphicsDropShadowEffect, QSplitter, QProgressDialog,
    QInputDialog, QAbstractItemView, QComboBox,
)

import updater

APP_VERSION = "1.0.4"                 # yeni sürüm için artır ve push et; GitHub "v<sürüm>" olarak yayınlar
UPDATE_REPO = "urnamed32/altyazi-editoru"  # güncellemelerin alınacağı GitHub deposu

# Sesle otomatik eşleştirme (konuşma tanıma) yalnızca Windows sürümünde var
HAS_ASR = sys.platform == "win32"

PLAY_RES_Y = 288  # libass'ın SRT için varsayılan referans yüksekliği


# ---------- zaman yardımcıları ----------
def ms_to_srt(ms):
    ms = max(0, int(ms))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return f"{h:02}:{m:02}:{s:02},{ms:03}"


def srt_to_ms(text):
    t = text.strip().replace(".", ",")
    m = re.fullmatch(r"(?:(\d+):)?(\d{1,2}):(\d{1,2})(?:,(\d{1,3}))?", t)
    if not m:
        raise ValueError(f"Geçersiz zaman: {text}")
    h, mi, s, f = m.groups()
    return ((int(h or 0) * 60 + int(mi)) * 60 + int(s)) * 1000 + int((f or "0").ljust(3, "0"))


def subs_to_srt(subs):
    out = []
    subs = [s for s in subs if s["text"].strip()]
    for i, s in enumerate(sorted(subs, key=lambda x: x["start"]), 1):
        out.append(f"{i}\n{ms_to_srt(s['start'])} --> {ms_to_srt(s['end'])}\n{s['text'].strip()}\n")
    return "\n".join(out)


def srt_to_subs(text):
    subs = []
    for block in re.split(r"\n\s*\n", text.replace("\r", "").strip()):
        lines = block.split("\n")
        for i, line in enumerate(lines):
            if "-->" in line:
                a, b = line.split("-->")
                subs.append({"start": srt_to_ms(a), "end": srt_to_ms(b.split()[0]),
                             "text": "\n".join(lines[i + 1:])})
                break
    return subs


def wrap2(text, width=42):
    """Metni en fazla iki satıra böler (ortaya yakın bir boşluktan)."""
    if len(text) <= width:
        return text
    mid = len(text) // 2
    cut = min((i for i, ch in enumerate(text) if ch == " "), key=lambda i: abs(i - mid), default=None)
    return text if cut is None else text[:cut] + "\n" + text[cut + 1:]


def youtube_txt_to_subs(text, max_chars=84, max_dur=7000, skip_tags=True):
    """YouTube '[mm:ss] metin' transkriptini altyazılara çevirir."""
    rows = []
    for line in text.replace("\r", "").split("\n"):
        line = line.strip()
        if not line:
            continue
        m = re.match(r"^\[(?:(\d+):)?(\d+):(\d+)\]\s*(.*)$", line)
        if m:
            h, mi, s, body = m.groups()
            t = ((int(h or 0) * 60 + int(mi)) * 60 + int(s)) * 1000
        else:
            t, body = (rows[-1][0] if rows else 0), line
        rows.append((t, body.strip()))

    subs = []
    for i, (start, body) in enumerate(rows):
        if not body or (skip_tags and re.fullmatch(r"(\[[^\]]*\]\s*)+", body)):
            continue
        nxt = next((rows[j][0] for j in range(i + 1, len(rows)) if rows[j][0] > start), start + 4000)
        end = min(nxt, start + max_dur)
        # uzun satırları parçalara böl, süreyi uzunluğa göre paylaştır
        chunks, cur = [], ""
        for w in body.split():
            if cur and len(cur) + 1 + len(w) > max_chars:
                chunks.append(cur)
                cur = w
            else:
                cur = f"{cur} {w}".strip()
        if cur:
            chunks.append(cur)
        total = sum(len(c) for c in chunks) or 1
        t = start
        for c in chunks:
            d = (end - start) * len(c) // total
            subs.append({"start": t, "end": max(t + 500, t + d), "text": wrap2(c)})
            t += d
    return subs


def is_tag(text):
    return bool(re.fullmatch(r"\s*(\[[^\]]*\]\s*)+", text))


def fix_fast_subs(subs, min_dur=1500, cps=17, max_chars=84, merge_gap=300, pad=80):
    """Çok hızlı geçen altyazıları komşusuyla birleştirir veya boşluğa doğru uzatır.
    Dönüş: (yeni liste, birleştirilen sayısı, uzatılan sayısı)"""
    subs = sorted(copy.deepcopy(subs), key=lambda s: s["start"])

    def need(s):  # okunabilmesi için gereken süre
        n = len(s["text"].replace("\n", " "))
        return max(min_dur, int(n / cps * 1000))

    def too_fast(s):
        return s["end"] - s["start"] < need(s)

    merged = 0
    out = []
    for s in subs:
        if out:
            p = out[-1]
            joined = (p["text"].replace("\n", " ") + " " + s["text"].replace("\n", " ")).strip()
            continues = not re.search(r"[.!?…»\"]\s*$", p["text"])  # önceki cümle yarım kalmış
            if (continues and not is_tag(p["text"]) and not is_tag(s["text"])
                    and s["start"] - p["end"] <= merge_gap
                    and len(joined) <= max_chars
                    and (too_fast(p) or too_fast(s))):
                p["end"] = s["end"]
                p["text"] = wrap2(joined)
                merged += 1
                continue
        out.append(s)

    extended = 0
    for i, s in enumerate(out):
        want = s["start"] + need(s)
        if s["end"] < want:
            limit = out[i + 1]["start"] - pad if i + 1 < len(out) else want
            new_end = min(want, max(s["end"], limit))
            if new_end > s["end"]:
                s["end"] = new_end
                extended += 1

    # hâlâ kısa kalanlar: süresi bol olan komşudan en fazla 0,5 sn ödünç al
    short_min = 1000
    for i, s in enumerate(out):
        lack = short_min - (s["end"] - s["start"])
        if lack <= 0:
            continue
        before = lack
        if i + 1 < len(out):
            n = out[i + 1]
            if n["start"] - s["end"] <= pad:
                spare = (n["end"] - n["start"]) - need(n)
                take = max(0, min(lack, spare, 500))
                n["start"] += take
                s["end"] += take
                lack -= take
        if lack > 0 and i > 0:
            p = out[i - 1]
            if s["start"] - p["end"] <= pad:
                spare = (p["end"] - p["start"]) - need(p)
                take = max(0, min(lack, spare, 500))
                p["end"] -= take
                s["start"] -= take
                lack -= take
        if lack < before:
            extended += 1
    return out, merged, extended


# ---------- sesle otomatik zamanlama ----------
def _norm_tokens(text):
    t = text.lower().replace("’", "'").replace("‘", "'")
    t = re.sub(r"\[[^\]]*\]", " ", t)
    t = re.sub(r"[^\w']+", " ", t)
    return [w for w in re.split(r"[\s']+", t) if w]


def align_subs_to_words(subs, words, min_dur=1200, cps=17, tail=500, pad=80):
    """subs: altyazı listesi, words: [(start_ms, end_ms, kelime), ...] (konuşma tanımadan).
    Metni değiştirmeden her altyazıya sesteki gerçek zamanı verir.
    Dönüş: (yeni liste, eşleşen altyazı sayısı)"""
    import difflib
    subs = sorted(copy.deepcopy(subs), key=lambda s: s["start"])
    ref, ref_sub = [], []
    for i, s in enumerate(subs):
        for tok in _norm_tokens(s["text"]):
            ref.append(tok)
            ref_sub.append(i)
    hyp, hyp_t = [], []
    for st, en, w in words:
        toks = _norm_tokens(w)
        for k, tok in enumerate(toks):  # "j'ai" gibi kelimeler bölünür, süre paylaştırılır
            a = st + (en - st) * k // len(toks)
            b = st + (en - st) * (k + 1) // len(toks)
            hyp.append(tok)
            hyp_t.append((a, b))

    sm = difflib.SequenceMatcher(None, ref, hyp, autojunk=False)
    hits = {}  # altyazı -> [ilk zaman, son zaman, eşleşen kelime sayısı]
    for blk in sm.get_matching_blocks():
        for k in range(blk.size):
            si = ref_sub[blk.a + k]
            a, b = hyp_t[blk.b + k]
            h = hits.setdefault(si, [a, b, 0])
            h[0], h[1], h[2] = min(h[0], a), max(h[1], b), h[2] + 1

    matched = 0
    for i, s in enumerate(subs):
        n = len(_norm_tokens(s["text"]))
        h = hits.get(i)
        if not h or n == 0 or h[2] < max(1, n // 3):
            continue  # güvenilir eşleşme yok: eski zaman kalır
        s["start"], s["end"] = max(0, h[0] - 100), h[1]
        s["_ok"] = True
        matched += 1

    # eşleşmeyen konuşma satırlarını komşu eşleşenlerin arasına yerleştir
    for i, s in enumerate(subs):
        if s.get("_ok") or is_tag(s["text"]):
            continue
        prev_end = next((subs[j]["end"] for j in range(i - 1, -1, -1) if subs[j].get("_ok")), None)
        next_start = next((subs[j]["start"] for j in range(i + 1, len(subs)) if subs[j].get("_ok")), None)
        if prev_end is not None and s["start"] < prev_end:
            d = prev_end - s["start"]
            s["start"] += d
            s["end"] += d
        if next_start is not None and s["end"] > next_start:
            s["end"] = max(s["start"] + 300, next_start - pad)

    subs.sort(key=lambda s: s["start"])
    # çakışmaları gider, okunabilir süreye uzat (bir sonraki altyazıya taşmadan)
    for i, s in enumerate(subs):
        nxt = subs[i + 1]["start"] - pad if i + 1 < len(subs) else None
        need = max(min_dur, int(len(s["text"].replace("\n", " ")) / cps * 1000))
        want = max(s["end"] + (0 if is_tag(s["text"]) else tail), s["start"] + need)
        s["end"] = want if nxt is None else max(min(want, nxt), min(s["end"], nxt))
        if s["end"] <= s["start"]:
            s["end"] = s["start"] + 300
        s.pop("_ok", None)
    return subs, matched


def decode_audio_16k(video_path, ffmpeg):
    """FFmpeg ile sesi 16 kHz mono float diziye çevirir."""
    import subprocess
    import numpy as np
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    out = subprocess.run([ffmpeg, "-nostdin", "-i", video_path, "-vn", "-ac", "1", "-ar", "16000",
                          "-f", "s16le", "-"], capture_output=True, creationflags=flags)
    if out.returncode != 0 or not out.stdout:
        raise RuntimeError("Ses okunamadı:\n" + out.stderr.decode(errors="ignore")[-800:])
    return np.frombuffer(out.stdout, np.int16).astype(np.float32) / 32768.0


def read_text_any(path):
    raw = open(path, "rb").read()
    for enc in ("utf-8-sig", "cp1254", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            pass


def find_ffmpeg():
    base = os.path.dirname(sys.executable if getattr(sys, "frozen", False) else os.path.abspath(__file__))
    for name in ("ffmpeg.exe", "ffmpeg"):
        p = os.path.join(base, name)
        if os.path.isfile(p):
            return p
    found = shutil.which("ffmpeg")
    if found:
        return found
    for p in ("/opt/homebrew/bin/ffmpeg", "/usr/local/bin/ffmpeg"):  # macOS Homebrew
        if os.path.isfile(p):
            return p
    # winget ile kurulduysa ve PATH henüz yenilenmediyse
    links = os.path.join(os.environ.get("LOCALAPPDATA", ""), "Microsoft", "WinGet", "Links", "ffmpeg.exe")
    if os.path.isfile(links):
        return links
    pkgs = os.path.join(os.environ.get("LOCALAPPDATA", ""), "Microsoft", "WinGet", "Packages")
    if os.path.isdir(pkgs):
        for root, _dirs, files in os.walk(pkgs):
            if "ffmpeg.exe" in files:
                return os.path.join(root, "ffmpeg.exe")
    try:  # programla birlikte gelen FFmpeg (Mac paketinde gömülü)
        import imageio_ffmpeg
        p = imageio_ffmpeg.get_ffmpeg_exe()
        if p and os.path.isfile(p):
            return p
    except Exception:
        pass
    return None


# ---------- konuşma tanıma iş parçacığı ----------
class AlignWorker(QThread):
    progress = Signal(int, str)
    done = Signal(object)      # kelime listesi
    failed = Signal(str)

    def __init__(self, video, ffmpeg, model_name="small"):
        super().__init__()
        self.video, self.ffmpeg, self.model_name = video, ffmpeg, model_name
        self.cancel = False

    def run(self):
        try:
            self.progress.emit(0, "Ses çıkarılıyor…")
            audio = decode_audio_16k(self.video, self.ffmpeg)
            if self.cancel:
                return
            self.progress.emit(1, "Konuşma tanıma modeli yükleniyor…\n(İlk seferde ~500 MB indirilir, birkaç dakika sürebilir.)")
            from faster_whisper import WhisperModel
            model = WhisperModel(self.model_name, device="cpu", compute_type="int8")
            segments, info = model.transcribe(audio, word_timestamps=True, beam_size=1,
                                              condition_on_previous_text=False, vad_filter=False)
            total = max(1.0, info.duration)
            words = []
            for seg in segments:
                if self.cancel:
                    return
                for w in (seg.words or []):
                    words.append((int(w.start * 1000), int(w.end * 1000), w.word))
                pct = min(99, 2 + int(seg.end / total * 97))
                self.progress.emit(pct, f"Dinleniyor… {ms_to_srt(seg.end * 1000)[:8]} / {ms_to_srt(total * 1000)[:8]}")
            self.done.emit(words)
        except Exception as e:  # noqa: BLE001
            self.failed.emit(f"{type(e).__name__}: {e}")


# ---------- güncelleme iş parçacıkları ----------
class UpdateCheckWorker(QThread):
    result = Signal(object)   # dict ya da None
    failed = Signal(str)

    def run(self):
        try:
            self.result.emit(updater.check_latest(UPDATE_REPO))
        except Exception as e:  # noqa: BLE001
            self.failed.emit(str(e))


class UpdateDownloadWorker(QThread):
    progress = Signal(int, int)
    done = Signal(str)
    failed = Signal(str)

    def __init__(self, url):
        super().__init__()
        self.url = url
        self.cancel = False

    def run(self):
        try:
            dest = os.path.join(tempfile.mkdtemp(prefix="altyazi_dl_"), updater.asset_name())
            updater.download(self.url, dest, lambda g, t: self.progress.emit(g, t), lambda: self.cancel)
            self.done.emit(dest)
        except Exception as e:  # noqa: BLE001
            self.failed.emit("" if self.cancel else str(e))


# ---------- altyazı düzenleme penceresi ----------
class EditDialog(QDialog):
    def __init__(self, parent, sub):
        super().__init__(parent)
        self.setWindowTitle("Altyazıyı düzenle")
        self.start = QLineEdit(ms_to_srt(sub["start"]))
        self.end = QLineEdit(ms_to_srt(sub["end"]))
        self.text = QPlainTextEdit(sub["text"])
        form = QFormLayout(self)
        form.addRow("Başlangıç", self.start)
        form.addRow("Bitiş", self.end)
        form.addRow("Metin", self.text)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        form.addRow(bb)

    def result_sub(self):
        s, e = srt_to_ms(self.start.text()), srt_to_ms(self.end.text())
        if e <= s:
            raise ValueError("Bitiş, başlangıçtan sonra olmalı.")
        return {"start": s, "end": e, "text": self.text.toPlainText()}


# ---------- video + önizleme ----------
class VideoView(QGraphicsView):
    def __init__(self):
        super().__init__()
        self.scene_ = QGraphicsScene(self)
        self.setScene(self.scene_)
        self.setStyleSheet(f"background:{C['video']}; border:none; border-top-left-radius:10px; border-top-right-radius:10px;")
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.video = QGraphicsVideoItem()
        self.scene_.addItem(self.video)
        self.caption = QGraphicsTextItem()
        self.caption.setZValue(1)
        shadow = QGraphicsDropShadowEffect()
        shadow.setBlurRadius(10)
        shadow.setOffset(0, 2)
        shadow.setColor(QColor(0, 0, 0, 230))
        self.caption.setGraphicsEffect(shadow)
        self.scene_.addItem(self.caption)
        self.video.nativeSizeChanged.connect(lambda _: self.relayout())
        self.font_size = 20
        self.color = QColor("white")
        self.text = ""

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self.relayout()

    def relayout(self):
        w, h = max(1, self.viewport().width()), max(1, self.viewport().height())
        ns = self.video.nativeSize()
        if ns.isValid() and ns.width() > 0:
            r = min(w / ns.width(), h / ns.height())
            vw, vh = ns.width() * r, ns.height() * r
        else:
            vw, vh = w, h
        x, y = (w - vw) / 2, (h - vh) / 2
        self.video.setSize(QSizeF(vw, vh))
        self.video.setPos(x, y)
        self.scene_.setSceneRect(QRectF(0, 0, w, h))
        self.vrect = QRectF(x, y, vw, vh)
        self.set_caption(self.text)

    def set_caption(self, text):
        self.text = text
        r = getattr(self, "vrect", QRectF(0, 0, 640, 360))
        f = QFont("Segoe UI")
        f.setPixelSize(max(8, int(self.font_size / PLAY_RES_Y * r.height())))
        f.setWeight(QFont.Medium)
        self.caption.setFont(f)
        self.caption.setDefaultTextColor(self.color)
        self.caption.setPlainText(text)
        opt = QTextOption(Qt.AlignHCenter)
        opt.setWrapMode(QTextOption.WordWrap)
        self.caption.document().setDefaultTextOption(opt)
        self.caption.setTextWidth(r.width() * 0.9)
        bh = self.caption.boundingRect().height()
        self.caption.setPos(r.x() + r.width() * 0.05, r.bottom() - bh - r.height() * 0.035)


# ---------- tema ----------
C = dict(
    bg="#0b1220", panel="#0f1828", border="#1c2738", card="#0f1a2a", header="#16213a",
    grid="#1b2639", sel="#1d5fc4", text="#e6edf6", muted="#9aabc3", btn="#152034",
    btn_border="#26344c", btn_hover="#1c2a42", accent="#3b82f6", green="#22c55e", video="#0a1220",
)

STYLE = f"""
* {{ font-family: 'Segoe UI'; font-size: 10.5pt; color: {C['text']}; }}
QMainWindow, QWidget#root {{ background: {C['bg']}; }}
QMenuBar {{ background: {C['bg']}; padding: 6px 8px; border-bottom: 1px solid {C['border']}; font-size: 13pt; }}
QMenuBar::item {{ background: transparent; padding: 7px 18px; border-radius: 6px; font-size: 13pt; }}
QMenuBar::item:selected {{ background: {C['btn_hover']}; }}
QMenu {{ background: {C['panel']}; border: 1px solid {C['border']}; padding: 6px; }}
QMenu::item {{ padding: 7px 28px 7px 14px; border-radius: 5px; }}
QMenu::item:selected {{ background: {C['sel']}; }}
QMenu::separator {{ height: 1px; background: {C['border']}; margin: 5px 8px; }}
QFrame#card {{ background: {C['panel']}; border: 1px solid {C['border']}; border-radius: 10px; }}
QFrame#tableCard {{ background: {C['card']}; border: 1px solid {C['border']}; border-radius: 8px; }}
QFrame#controls {{ background: {C['panel']}; border-top: 1px solid {C['border']};
                   border-bottom-left-radius: 10px; border-bottom-right-radius: 10px; }}
QLabel#title {{ font-size: 12.5pt; font-weight: 600; }}
QLabel#time {{ font-size: 11pt; }}
QTableWidget {{ background: {C['card']}; border: none; outline: 0; gridline-color: {C['grid']};
               selection-background-color: {C['sel']}; selection-color: white; font-size: 11pt; }}
QTableWidget::item {{ border-bottom: 1px solid {C['grid']}; padding: 0 8px; }}
QTableWidget::item:selected {{ background: {C['sel']}; color: white; }}
QHeaderView::section {{ background: {C['header']}; color: {C['text']}; border: none;
                        border-right: 1px solid {C['grid']}; border-bottom: 1px solid {C['grid']};
                        padding: 7px; font-size: 11pt; }}
QTableCornerButton::section {{ background: {C['header']}; border: none; }}
QPlainTextEdit#metin {{ background: {C['bg']}; border: 1px solid {C['btn_border']}; border-radius: 8px;
                        padding: 6px 8px; font-size: 13pt; }}
QPlainTextEdit#metin:focus {{ border: 1px solid {C['accent']}; }}
QPushButton {{ background: {C['btn']}; border: 1px solid {C['btn_border']}; border-radius: 7px;
               padding: 9px 16px; font-size: 11.5pt; }}
QPushButton:hover {{ background: {C['btn_hover']}; }}
QPushButton:pressed {{ background: {C['sel']}; }}
QPushButton#icon {{ padding: 6px; border: none; background: transparent; }}
QPushButton#icon:hover {{ background: {C['btn_hover']}; }}
QPushButton#play {{ padding: 6px; }}
QSlider::groove:horizontal {{ height: 5px; background: #3a4558; border-radius: 2px; }}
QSlider::sub-page:horizontal {{ background: {C['accent']}; border-radius: 2px; }}
QSlider::handle:horizontal {{ background: #ffffff; width: 16px; height: 16px; margin: -6px 0; border-radius: 8px; }}
QComboBox {{ background: {C['btn']}; border: 1px solid {C['btn_border']}; border-radius: 7px;
             padding: 5px 10px; min-width: 52px; font-size: 11pt; }}
QComboBox::drop-down {{ border: none; width: 22px; }}
QComboBox::down-arrow {{ image: url(ARROW_PNG); width: 12px; height: 12px; }}
QComboBox QAbstractItemView {{ background: {C['panel']}; border: 1px solid {C['border']};
                               selection-background-color: {C['sel']}; }}
QScrollBar:vertical {{ background: transparent; width: 8px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: #34425a; border-radius: 4px; min-height: 30px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}
QSplitter::handle {{ background: transparent; width: 12px; }}
QStatusBar {{ background: {C['bg']}; color: {C['muted']}; }}
QToolTip {{ background: {C['panel']}; color: {C['text']}; border: 1px solid {C['border']}; padding: 4px; }}
QDialog, QMessageBox, QInputDialog, QProgressDialog {{ background: {C['panel']}; }}
QLineEdit, QSpinBox, QDoubleSpinBox {{ background: {C['bg']}; border: 1px solid {C['btn_border']};
                                       border-radius: 6px; padding: 5px; }}
QPlainTextEdit {{ background: {C['bg']}; border: 1px solid {C['btn_border']}; border-radius: 6px; }}
QPushButton#primary {{ background: {C['sel']}; border: 1px solid #2f6fd6; color: white; font-weight: 600; }}
QPushButton#primary:hover {{ background: #2a6ad3; }}
QPushButton#primary:disabled {{ background: #22324d; color: #7d8ba1; border-color: #22324d; }}
QPushButton#big {{ background: {C['sel']}; border: none; color: white; font-size: 14pt; font-weight: 600;
                   padding: 14px 34px; border-radius: 10px; }}
QPushButton#big:hover {{ background: #2a6ad3; }}
QPushButton#bigAlt {{ font-size: 12.5pt; padding: 12px 26px; border-radius: 10px; }}
QPushButton:disabled {{ color: #5f6d82; background: #121b2c; border-color: #1d2738; }}
QLabel#hint {{ color: {C['muted']}; font-size: 10.5pt; }}
QLabel#err {{ color: #f87171; font-size: 10pt; }}
QLabel#dirty {{ color: #fbbf24; font-size: 10.5pt; padding-right: 10px; }}
QLabel#edTitle {{ font-size: 11pt; font-weight: 600; }}
QLabel#field {{ color: {C['muted']}; font-size: 10pt; }}
QLineEdit#time {{ font-size: 11pt; font-family: 'Segoe UI'; padding: 6px 8px; }}
QDoubleSpinBox#dur {{ font-size: 11pt; padding: 6px 8px; }}
QDoubleSpinBox#dur::up-button, QDoubleSpinBox#dur::down-button {{ width: 0px; border: none; }}
QFrame#toast {{ background: #1f2a3f; border: 1px solid #33425e; border-radius: 10px; }}
QFrame#toast QLabel {{ font-size: 11pt; }}
QFrame#toast QPushButton {{ background: transparent; border: none; color: #60a5fa; font-weight: 600; padding: 4px 8px; }}
"""


if sys.platform == "darwin":
    # Mac'te 1pt ekranda daha küçük görünür; Windows'takiyle aynı boyda olsun
    STYLE = re.sub(r"(\d+(?:\.\d+)?)pt", lambda m: f"{float(m.group(1)) * 1.3:.1f}pt", STYLE)


def make_icon(kind, size=40, color="#ffffff"):
    """Basit vektör simgeler (oynat, duraklat, ses, sessiz, tam ekran, ok, uygulama)."""
    from PySide6.QtGui import QPixmap, QPainter, QPolygonF, QPen, QIcon, QBrush
    from PySide6.QtCore import QPointF
    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    col = QColor(color)
    s = size
    if kind == "play":
        p.setBrush(col); p.setPen(Qt.NoPen)
        p.drawPolygon(QPolygonF([QPointF(s*.34, s*.24), QPointF(s*.34, s*.76), QPointF(s*.76, s*.5)]))
    elif kind == "pause":
        p.setBrush(col); p.setPen(Qt.NoPen)
        p.drawRoundedRect(QRectF(s*.30, s*.24, s*.13, s*.52), 2, 2)
        p.drawRoundedRect(QRectF(s*.57, s*.24, s*.13, s*.52), 2, 2)
    elif kind in ("vol", "mute"):
        p.setBrush(col); p.setPen(Qt.NoPen)
        p.drawPolygon(QPolygonF([QPointF(s*.16, s*.40), QPointF(s*.30, s*.40), QPointF(s*.48, s*.24),
                                 QPointF(s*.48, s*.76), QPointF(s*.30, s*.60), QPointF(s*.16, s*.60)]))
        pen = QPen(col, s*.07, Qt.SolidLine, Qt.RoundCap)
        p.setPen(pen); p.setBrush(Qt.NoBrush)
        if kind == "vol":
            p.drawArc(QRectF(s*.40, s*.36, s*.20, s*.28), -60*16, 120*16)
            p.drawArc(QRectF(s*.38, s*.24, s*.36, s*.52), -60*16, 120*16)
        else:
            p.drawLine(QPointF(s*.58, s*.38), QPointF(s*.80, s*.62))
            p.drawLine(QPointF(s*.80, s*.38), QPointF(s*.58, s*.62))
    elif kind == "full":
        pen = QPen(col, s*.07, Qt.SolidLine, Qt.SquareCap)
        p.setPen(pen)
        a, b, L = s*.22, s*.78, s*.17
        for (x, y, dx, dy) in ((a, a, 1, 1), (b, a, -1, 1), (a, b, 1, -1), (b, b, -1, -1)):
            p.drawLine(QPointF(x, y), QPointF(x + dx*L, y)); p.drawLine(QPointF(x, y), QPointF(x, y + dy*L))
    elif kind == "arrow":
        pen = QPen(col, s*.12, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
        p.setPen(pen)
        p.drawPolyline(QPolygonF([QPointF(s*.2, s*.38), QPointF(s*.5, s*.66), QPointF(s*.8, s*.38)]))
    elif kind == "active":
        p.setBrush(QColor(C["green"])); p.setPen(Qt.NoPen)
        p.drawPolygon(QPolygonF([QPointF(s*.25, s*.18), QPointF(s*.25, s*.82), QPointF(s*.82, s*.5)]))
    elif kind == "app":
        p.setBrush(QColor("#2563eb")); p.setPen(Qt.NoPen)
        p.drawRoundedRect(QRectF(s*.06, s*.14, s*.88, s*.72), s*.12, s*.12)
        p.setBrush(QColor("#ffffff"))
        p.drawRoundedRect(QRectF(s*.20, s*.56, s*.60, s*.08), 2, 2)
        p.drawRoundedRect(QRectF(s*.28, s*.70, s*.44, s*.07), 2, 2)
        p.setBrush(QColor("#93c5fd"))
        p.drawPolygon(QPolygonF([QPointF(s*.42, s*.26), QPointF(s*.42, s*.46), QPointF(s*.60, s*.36)]))
    p.end()
    if kind == "arrow":
        return pm
    return QIcon(pm)


def dark_title_bar(widget):
    """Windows 10/11'de başlık çubuğunu koyu ve tema rengiyle aynı yapar."""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        hwnd = int(widget.winId())
        val = ctypes.c_int(1)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(val), ctypes.sizeof(val))
        c = QColor(C["bg"])
        ref = ctypes.c_int(c.red() | (c.green() << 8) | (c.blue() << 16))
        ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 35, ctypes.byref(ref), ctypes.sizeof(ref))
    except Exception:
        pass


def card(name="card"):
    from PySide6.QtWidgets import QFrame
    f = QFrame()
    f.setObjectName(name)
    return f


# ---------- ana pencere ----------
VIDEO_EXT = {".mp4", ".mkv", ".mov", ".avi", ".webm", ".wmv", ".m4v", ".flv", ".mpg", ".mpeg", ".ts"}


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        from PySide6.QtCore import QSize, QTimer
        from PySide6.QtWidgets import QStackedWidget, QGridLayout
        self.setWindowIcon(make_icon("app", 64))
        scr = QApplication.primaryScreen().availableGeometry()
        self.resize(min(1500, int(scr.width() * 0.92)), min(920, int(scr.height() * 0.9)))
        self.setMinimumSize(980, 620)
        self.setAcceptDrops(True)

        self.subs, self.undo_stack, self.redo_stack = [], [], []
        self.video_path = None
        self._prev_video = None
        self.video_ok = False
        self.project_path = None
        self.srt_path = None
        self.dirty = False
        self.draft = None          # henüz listeye eklenmemiş yeni altyazı
        self.cur = None            # düzenleyicide açık olan satır (self.subs içindeki nesne)
        self.default_dur = 3000
        self._active_row = -1
        self._edit_snap = False
        self._loading = False
        self._prog = False         # program kendi seçim yaparken video atlamasın
        self._stop_at = None       # "Bu satırı oynat" bitiş noktası

        self.player = QMediaPlayer(self)
        self.audio = QAudioOutput(self)
        self.player.setAudioOutput(self.audio)
        if self.audio:
            self.audio.setVolume(1.0)
            self._media_devices = QMediaDevices(self)
            self._media_devices.audioOutputsChanged.connect(self.follow_default_audio)
        self.view = VideoView()
        self.view.setAcceptDrops(False)
        self.player.setVideoOutput(self.view.video)
        self.ic = {k: make_icon(k) for k in ("play", "pause", "vol", "mute", "full")}
        self.ic_active = make_icon("active", 36)

        # ================= SOL: video =================
        self.play_btn = QPushButton()
        self.play_btn.setObjectName("play")
        self.play_btn.setIcon(self.ic["play"])
        self.play_btn.setIconSize(QSize(24, 24))
        self.play_btn.setFixedSize(64, 40)
        self.play_btn.setToolTip("Oynat / Duraklat (Boşluk)")
        self.play_btn.clicked.connect(self.toggle_play)
        self.vol_btn = QPushButton()
        self.vol_btn.setObjectName("icon")
        self.vol_btn.setIcon(self.ic["vol"])
        self.vol_btn.setIconSize(QSize(26, 26))
        self.vol_btn.setToolTip("Sesi kapat / aç")
        self.vol_btn.clicked.connect(self.toggle_mute)
        self.slider = QSlider(Qt.Horizontal)
        self.slider.sliderMoved.connect(self.seek)
        self.slider.setMinimumWidth(120)
        self.time_lbl = QLabel("00:00:00,000 / 00:00:00,000")
        self.time_lbl.setObjectName("time")
        self.speed = QComboBox()
        for label, rate in (("0.5x", 0.5), ("0.75x", 0.75), ("1x", 1.0), ("1.25x", 1.25)):
            self.speed.addItem(label, rate)
        self.speed.setCurrentIndex(2)
        self.speed.setToolTip("Oynatma hızı")
        self.speed.currentIndexChanged.connect(lambda _: self.player.setPlaybackRate(self.speed.currentData()))
        self.full_btn = QPushButton()
        self.full_btn.setObjectName("icon")
        self.full_btn.setIcon(self.ic["full"])
        self.full_btn.setIconSize(QSize(26, 26))
        self.full_btn.setToolTip("Tam ekran (F11)")
        self.full_btn.clicked.connect(self.toggle_fullscreen)
        for b in (self.play_btn, self.vol_btn, self.full_btn, self.speed):
            b.setFocusPolicy(Qt.NoFocus)

        self.controls = card("controls")
        ctl = QHBoxLayout(self.controls)
        ctl.setContentsMargins(14, 10, 14, 10)
        ctl.setSpacing(12)
        for wdg, st in ((self.play_btn, 0), (self.vol_btn, 0), (self.slider, 1), (self.time_lbl, 0),
                        (self.speed, 0), (self.full_btn, 0)):
            ctl.addWidget(wdg, st)

        # video yokken gösterilen sayfa
        empty_v = QWidget()
        empty_v.setObjectName("emptyV")
        empty_v.setAttribute(Qt.WA_StyledBackground, True)
        empty_v.setStyleSheet(f"QWidget#emptyV {{ background:{C['video']}; border-top-left-radius:10px;"
                              f" border-top-right-radius:10px; }}")
        ev = QVBoxLayout(empty_v)
        ev.addStretch(1)
        b = QPushButton("  Video aç")
        b.setObjectName("big")
        b.setIcon(make_icon("play", 32))
        b.setIconSize(QSize(22, 22))
        b.setCursor(Qt.PointingHandCursor)
        b.clicked.connect(lambda: self.open_video())
        ev.addWidget(b, 0, Qt.AlignHCenter)
        h = QLabel("veya video dosyasını bu pencereye sürükleyip bırak")
        h.setObjectName("hint")
        ev.addSpacing(8)
        ev.addWidget(h, 0, Qt.AlignHCenter)
        h2 = QLabel("Video olmadan da SRT açıp düzenleyebilirsin.")
        h2.setObjectName("hint")
        ev.addWidget(h2, 0, Qt.AlignHCenter)
        ev.addStretch(1)
        self.left_stack = QStackedWidget()
        self.left_stack.addWidget(empty_v)
        self.left_stack.addWidget(self.view)

        left = card()
        lv = QVBoxLayout(left)
        lv.setContentsMargins(1, 1, 1, 1)
        lv.setSpacing(0)
        lv.addWidget(self.left_stack, 1)
        lv.addWidget(self.controls)

        # ================= SAĞ: altyazılar =================
        title = QLabel("Altyazılar")
        title.setObjectName("title")
        self.count_lbl = QLabel("")
        self.count_lbl.setObjectName("hint")
        self.add_btn = QPushButton("+  Altyazı ekle")
        self.add_btn.setObjectName("primary")
        self.add_btn.setToolTip("Videonun şu anki konumuna yeni altyazı (Ctrl+Enter)")
        self.add_btn.setFocusPolicy(Qt.NoFocus)
        self.add_btn.clicked.connect(self.new_draft)
        top = QHBoxLayout()
        top.addWidget(title)
        top.addSpacing(8)
        top.addWidget(self.count_lbl)
        top.addStretch(1)
        top.addWidget(self.add_btn)

        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["#", "Başlangıç", "Bitiş", "Metin"])
        hh = self.table.horizontalHeader()
        for c, w in ((0, 70), (1, 122), (2, 122)):
            hh.setSectionResizeMode(c, QHeaderView.Fixed)
            self.table.setColumnWidth(c, w)
        hh.setSectionResizeMode(3, QHeaderView.Stretch)
        hh.setDefaultAlignment(Qt.AlignCenter)
        self.table.horizontalHeaderItem(3).setTextAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        hh.setHighlightSections(False)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(36)
        self.table.setShowGrid(False)
        self.table.setIconSize(QSize(12, 12))
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setWordWrap(False)
        self.table.setAcceptDrops(False)
        self.table.viewport().setAcceptDrops(False)
        self.table.viewport().installEventFilter(self)
        self.table.cellClicked.connect(self.on_row_clicked)
        self.table.itemSelectionChanged.connect(self.on_select)
        tcard = card("tableCard")
        tl = QVBoxLayout(tcard)
        tl.setContentsMargins(1, 1, 1, 1)
        tl.addWidget(self.table)

        # liste boşken gösterilen sayfa
        empty_s = QWidget()
        es = QVBoxLayout(empty_s)
        es.addStretch(1)
        lab = QLabel("Henüz altyazı yok")
        lab.setStyleSheet("font-size: 14pt; font-weight: 600;")
        es.addWidget(lab, 0, Qt.AlignHCenter)
        es.addSpacing(14)
        row = QHBoxLayout()
        row.addStretch(1)
        b1 = QPushButton("SRT aç")
        b1.setObjectName("bigAlt")
        b1.clicked.connect(lambda: self.import_srt())
        b2 = QPushButton("+  Altyazı ekle")
        b2.setObjectName("big")
        b2.clicked.connect(self.new_draft)
        for bb in (b1, b2):
            bb.setCursor(Qt.PointingHandCursor)
            row.addWidget(bb)
        row.addStretch(1)
        es.addLayout(row)
        es.addSpacing(10)
        h3 = QLabel("veya .srt dosyasını bu pencereye sürükleyip bırak")
        h3.setObjectName("hint")
        es.addWidget(h3, 0, Qt.AlignHCenter)
        es.addStretch(1)
        self.right_stack = QStackedWidget()
        self.right_stack.addWidget(empty_s)
        self.right_stack.addWidget(tcard)

        # ----- düzenleyici -----
        self.ed_title = QLabel("")
        self.ed_title.setObjectName("edTitle")
        self.ed_hint = QLabel("Düzenlemek için listeden bir satır seç ya da “+ Altyazı ekle”ye tıkla.")
        self.ed_hint.setObjectName("hint")
        self.ed_hint.setWordWrap(True)

        self.ed_start = QLineEdit()
        self.ed_end = QLineEdit()
        for le in (self.ed_start, self.ed_end):
            le.setObjectName("time")
            le.setAcceptDrops(False)
            le.setMinimumWidth(118)
        self.ed_start.editingFinished.connect(lambda: self.on_time_field("start"))
        self.ed_end.editingFinished.connect(lambda: self.on_time_field("end"))
        self.ed_dur = QDoubleSpinBox()
        self.ed_dur.setObjectName("dur")
        self.ed_dur.setRange(0.1, 600)
        self.ed_dur.setDecimals(3)
        self.ed_dur.setSingleStep(0.5)
        self.ed_dur.setSuffix(" sn")
        self.ed_dur.setKeyboardTracking(False)

        self.ed_dur.valueChanged.connect(self.on_dur_changed)
        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(3)
        for c, (txt, wdg) in enumerate((("Başlangıç", self.ed_start), ("Bitiş", self.ed_end), ("Süre", self.ed_dur))):
            l = QLabel(txt)
            l.setObjectName("field")
            grid.addWidget(l, 0, c)
            grid.addWidget(wdg, 1, c)
        self.ed_err = QLabel("")
        self.ed_err.setObjectName("err")
        self.ed_err.setWordWrap(True)

        mlabel = QLabel("Metin")
        mlabel.setObjectName("field")
        self.input = QPlainTextEdit()
        self.input.setObjectName("metin")
        self.input.setPlaceholderText("Altyazı metnini yaz… (Enter: yeni satır)")
        self.input.setFixedHeight(66)
        self.input.setAcceptDrops(False)
        self.input.setUndoRedoEnabled(False)
        self.input.textChanged.connect(self.on_text_edit)
        self.input.installEventFilter(self)

        self.b_start = QPushButton("Başlangıcı buraya al (F5)")
        self.b_end = QPushButton("Bitişi buraya al (F6)")
        self.b_play = QPushButton("▶  Bu satırı oynat")
        self.b_start.setToolTip("Videonun şu anki konumunu başlangıç yap")
        self.b_end.setToolTip("Videonun şu anki konumunu bitiş yap")
        self.b_play.setToolTip("Satırı 0,5 sn önce başlatıp 0,5 sn sonra durdur")
        self.b_start.clicked.connect(self.set_start_now)
        self.b_end.clicked.connect(self.set_end_now)
        self.b_play.clicked.connect(self.play_line)
        r1 = QHBoxLayout()
        r1.setSpacing(10)
        for bb in (self.b_start, self.b_end):
            r1.addWidget(bb, 1)

        self.b_minus = QPushButton("−0,1 sn")
        self.b_plus = QPushButton("+0,1 sn")
        self.b_minus.setToolTip("Satırı 0,1 sn geri kaydır, süre aynı kalır (Alt+←)")
        self.b_plus.setToolTip("Satırı 0,1 sn ileri kaydır, süre aynı kalır (Alt+→)")
        self.b_minus.clicked.connect(lambda: self.nudge(-100))
        self.b_plus.clicked.connect(lambda: self.nudge(100))
        self.b_delete = QPushButton("Sil")
        self.b_delete.setToolTip("Seçili satırı sil (Delete)")
        self.b_delete.clicked.connect(self.delete_sub)
        self.b_cancel = QPushButton("Vazgeç")
        self.b_cancel.clicked.connect(self.cancel_draft)
        self.b_commit = QPushButton("Ekle")
        self.b_commit.setObjectName("primary")
        self.b_commit.setToolTip("Taslağı listeye ekle (Ctrl+Enter)")
        self.b_commit.clicked.connect(self.commit_draft)
        shift_l = QLabel("Satırı kaydır")
        shift_l.setObjectName("field")
        r2 = QHBoxLayout()
        r2.setSpacing(10)
        r2.addWidget(self.b_play, 1)
        r2.addSpacing(6)
        r2.addWidget(shift_l)
        r2.addWidget(self.b_minus)
        r2.addWidget(self.b_plus)
        title_row = QHBoxLayout()
        title_row.addWidget(self.ed_title, 1)
        title_row.addWidget(self.b_delete)
        self.draft_row = QWidget()
        dr = QHBoxLayout(self.draft_row)
        dr.setContentsMargins(0, 0, 0, 0)
        dr.addWidget(QLabel(""), 1)
        dr.addWidget(self.b_cancel)
        dr.addWidget(self.b_commit)
        self.b_commit.setMinimumWidth(110)
        for bb in (self.b_start, self.b_end, self.b_play, self.b_minus, self.b_plus,
                   self.b_delete, self.b_cancel, self.b_commit):
            bb.setFocusPolicy(Qt.NoFocus)
        for bb in (self.b_start, self.b_end, self.b_play, self.b_minus, self.b_plus, self.b_delete, self.b_cancel):
            bb.setStyleSheet("padding: 8px 12px; font-size: 11pt;")

        self.editor = QWidget()
        edl = QVBoxLayout(self.editor)
        edl.setContentsMargins(0, 0, 0, 0)
        edl.setSpacing(8)
        edl.addLayout(title_row)
        edl.addLayout(grid)
        edl.addWidget(self.ed_err)
        edl.addWidget(mlabel)
        edl.addWidget(self.input)
        edl.addWidget(self.draft_row)
        edl.addLayout(r1)
        edl.addLayout(r2)

        self.right = card()
        self.right.setMinimumWidth(440)
        rv = QVBoxLayout(self.right)
        rv.setContentsMargins(14, 12, 14, 14)
        rv.setSpacing(10)
        rv.addLayout(top)
        rv.addWidget(self.right_stack, 1)
        rv.addSpacing(4)
        rv.addWidget(self.ed_hint)
        rv.addWidget(self.editor)

        # gizli stil ayarları
        self.size_spin = QSpinBox()
        self.size_spin.setRange(8, 80)
        self.size_spin.setValue(20)
        self.size_spin.valueChanged.connect(self.style_changed)

        self.split = QSplitter()
        self.split.addWidget(left)
        self.split.addWidget(self.right)
        self.split.setStretchFactor(0, 55)
        self.split.setStretchFactor(1, 45)
        self.split.setSizes([550, 450])
        self.split.setChildrenCollapsible(False)
        root = QWidget()
        root.setObjectName("root")
        rl = QVBoxLayout(root)
        rl.setContentsMargins(12, 12, 12, 12)
        rl.addWidget(self.split)
        self.setCentralWidget(root)

        # ----- silme bildirimi -----
        from PySide6.QtWidgets import QFrame
        self.toast = QFrame(self)
        self.toast.setObjectName("toast")
        tlay = QHBoxLayout(self.toast)
        tlay.setContentsMargins(16, 8, 10, 8)
        self.toast_lbl = QLabel("")
        self.toast_btn = QPushButton("Geri al")
        self.toast_btn.setCursor(Qt.PointingHandCursor)
        self.toast_btn.clicked.connect(lambda: (self.undo(), self.toast.hide()))
        tlay.addWidget(self.toast_lbl)
        tlay.addWidget(self.toast_btn)
        self.toast.hide()
        self.toast_timer = QTimer(self)
        self.toast_timer.setSingleShot(True)
        self.toast_timer.timeout.connect(self.toast.hide)
        self.idle_timer = QTimer(self)
        self.idle_timer.setSingleShot(True)
        self.idle_timer.setInterval(1500)
        self.idle_timer.timeout.connect(lambda: setattr(self, "_edit_snap", False))

        self.player.positionChanged.connect(self.on_position)
        self.player.durationChanged.connect(lambda d: self.slider.setRange(0, d))
        self.player.playbackStateChanged.connect(
            lambda s: self.play_btn.setIcon(self.ic["pause" if s == QMediaPlayer.PlayingState else "play"]))
        self.player.errorOccurred.connect(self.on_video_error)
        self.player.mediaStatusChanged.connect(self.on_media_status)

        self.build_menu()
        sb = self.statusBar()
        sb.setSizeGripEnabled(False)
        sb.messageChanged.connect(lambda m: sb.setVisible(bool(m)))
        sb.hide()
        self.refresh()
        self.update_title()
        dark_title_bar(self)
        self._force_close = False
        if updater.is_frozen() and "OWNER/" not in UPDATE_REPO:
            QTimer.singleShot(4000, lambda: self.check_updates(silent=True))
            err = updater.last_update_error()
            if err:
                QTimer.singleShot(1500, lambda: QMessageBox.warning(
                    self, "Güncelleme tamamlanamadı",
                    "Son güncelleme kurulamadı, eski sürümle devam ediliyor.\n"
                    "Yardım > Güncellemeleri denetle ile tekrar deneyebilirsin.\n\n" + err[-800:]))

    # ================= menü, üst çubuk, kısayollar =================
    def _menu(self, title, items):
        m = self.menuBar().addMenu(title)
        acts = {}
        for it in items:
            if it is None:
                m.addSeparator()
                continue
            name, key, fn = it
            a = QAction(name, self)
            if key:
                a.setShortcut(QKeySequence(key))
            a.triggered.connect(fn)
            m.addAction(a)
            acts[name] = a
        return acts

    def build_menu(self):
        self._menu("Dosya", [
            ("Video aç…", "Ctrl+O", lambda: self.open_video()),
            ("SRT aç…", "Ctrl+I", lambda: self.import_srt()),
            ("YouTube transkripti içe aktar (.txt)…", "Ctrl+T", lambda: self.import_youtube_txt()),
            None,
            ("Proje aç…", "Ctrl+Shift+O", self.open_project),
            ("Projeyi kaydet…", None, self.save_project),
        ])
        self._menu("Düzen", [
            ("Geri al", "Ctrl+Z", self.undo),
            ("Yinele", "Ctrl+Y", self.redo),
            None,
            ("Altyazı ekle / Taslağı ekle", "Ctrl+Return", self.add_shortcut),
            ("Seçili satırı sil", "Delete", self.delete_sub),
            ("Seçili satırı ayrı pencerede düzenle…", "F2", lambda: self.edit_sub(self.table.currentRow())),
            None,
            ("Yazı boyutu…", None, self.pick_size),
            ("Yazı rengi…", None, self.pick_color),
        ])
        acts = self._menu("Zamanlama", [
            ("Başlangıcı buraya al", "F5", self.set_start_now),
            ("Bitişi buraya al", "F6", self.set_end_now),
            ("Bu satırı oynat", "Ctrl+P", self.play_line),
            ("Satırı 0,1 sn geri kaydır", "Alt+Left", lambda: self.nudge(-100)),
            ("Satırı 0,1 sn ileri kaydır", "Alt+Right", lambda: self.nudge(100)),
            None,
        ] + ([("Zamanları sesle otomatik eşleştir…", "Ctrl+M", self.auto_align)] if HAS_ASR else []) + [
            ("Hızlı geçen altyazıları düzelt", "Ctrl+H", self.fix_fast),
            None,
            ("Seçiliden sonrasını kaydır…", None, self.shift_from_selected),
            ("Tüm altyazıları kaydır…", None, self.shift_all),
        ])
        self.video_acts = [acts["Başlangıcı buraya al"], acts["Bitişi buraya al"], acts["Bu satırı oynat"]]
        if HAS_ASR:
            self.video_acts.append(acts["Zamanları sesle otomatik eşleştir…"])
        self.save_acts = self._menu("Kaydet", [
            ("SRT kaydet", "Ctrl+S", self.save_srt),
            ("SRT'yi farklı kaydet…", "Ctrl+Shift+S", self.save_srt_as),
            None,
            ("Altyazılı video oluştur…", "Ctrl+Shift+E", self.export_video),
        ])
        self._menu("Yardım", [
            ("Güncellemeleri denetle…", None, lambda: self.check_updates(silent=False)),
            ("Hakkında", None, self.show_about),
        ])
        for key, fn in (("F11", self.toggle_fullscreen), ("Escape", self.on_escape),
                        ("Space", self.toggle_play),
                        ("Left", lambda: self.seek(max(0, self.player.position() - 2000))),
                        ("Right", lambda: self.seek(self.player.position() + 2000))):
            a = QAction(self)
            a.setShortcut(QKeySequence(key))
            a.triggered.connect(fn)
            self.addAction(a)

        # üst çubuğun sağı: durum + görünür kaydet düğmeleri
        corner = QWidget()
        cl = QHBoxLayout(corner)
        cl.setContentsMargins(0, 0, 4, 0)
        cl.setSpacing(10)
        self.dirty_lbl = QLabel("● Kaydedilmemiş değişiklikler")
        self.dirty_lbl.setObjectName("dirty")
        self.dirty_lbl.setMinimumWidth(self.dirty_lbl.sizeHint().width() + 4)
        self.vid_btn = QPushButton("Altyazılı video oluştur")
        self.vid_btn.setToolTip("Altyazıyı videoya gömüp yeni MP4 oluştur")
        self.vid_btn.clicked.connect(self.export_video)
        self.save_btn = QPushButton("SRT kaydet")
        self.save_btn.setObjectName("primary")
        self.save_btn.setToolTip("Ctrl+S")
        self.save_btn.clicked.connect(self.save_srt)
        for bb in (self.vid_btn, self.save_btn):
            bb.setFocusPolicy(Qt.NoFocus)
            bb.setStyleSheet("padding: 6px 16px; font-size: 10.5pt;")
        cl.addWidget(self.dirty_lbl)
        cl.addWidget(self.vid_btn)
        cl.addWidget(self.save_btn)
        self._corner = corner
        self.menuBar().setNativeMenuBar(False)  # Mac'te de menü ve kaydet düğmeleri pencerede kalsın
        self.menuBar().setCornerWidget(corner, Qt.TopRightCorner)

    def eventFilter(self, obj, ev):
        try:
            return self._event_filter(obj, ev)
        except RuntimeError:  # pencere kapanırken nesneler silinmiş olabilir
            return False

    def _event_filter(self, obj, ev):
        from PySide6.QtCore import QEvent
        table, inp = getattr(self, "table", None), getattr(self, "input", None)
        if table is None or inp is None:
            return False
        if obj is table.viewport() and ev.type() == QEvent.MouseButtonDblClick:
            if self.table.indexAt(ev.position().toPoint()).row() >= 0:
                self.input.setFocus()
                self.input.moveCursor(self.input.textCursor().MoveOperation.End)
                return True
        if obj is self.input:
            if ev.type() in (QEvent.ShortcutOverride, QEvent.KeyPress) and \
                    (ev.matches(QKeySequence.Undo) or ev.matches(QKeySequence.Redo)):
                if ev.type() == QEvent.KeyPress:
                    (self.undo if ev.matches(QKeySequence.Undo) else self.redo)()
                ev.accept()
                return True
            if ev.type() == QEvent.FocusOut:
                self._edit_snap = False  # yeni yazma oturumu yeni geri alma adımı olsun
        return super().eventFilter(obj, ev)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self.place_toast()

    def on_escape(self):
        if self.isFullScreen():
            self.exit_fullscreen()
        elif self.draft is not None:
            self.cancel_draft()

    # ================= sürükle bırak =================
    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dragMoveEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        files = [u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()]
        e.acceptProposedAction()
        bad = []
        # önce video, sonra altyazı
        for p in sorted(files, key=lambda x: os.path.splitext(x)[1].lower() not in VIDEO_EXT):
            ext = os.path.splitext(p)[1].lower()
            if ext in VIDEO_EXT:
                self.open_video(p)
            elif ext == ".srt":
                self.import_srt(p)
            elif ext == ".txt":
                self.import_youtube_txt(p)
            else:
                bad.append(os.path.basename(p) or p)
        if bad:
            QMessageBox.warning(self, "Desteklenmeyen dosya",
                                "Bu dosya açılamadı: " + ", ".join(bad) +
                                "\n\nVideo (MP4, MKV, MOV…) veya altyazı (SRT) dosyası bırakabilirsin.")

    # ================= video =================
    def open_video(self, path=None):
        if not path:
            path, _ = QFileDialog.getOpenFileName(
                self, "Video seç", self.start_dir(),
                "Video (*.mp4 *.mkv *.mov *.avi *.webm *.wmv *.m4v *.flv *.mpg *.mpeg *.ts);;Tümü (*)")
        if not path:
            return
        if not os.path.isfile(path):
            return QMessageBox.warning(self, "Video açılamadı", f"Dosya bulunamadı:\n{path}")
        if os.path.splitext(path)[1].lower() not in VIDEO_EXT:
            return QMessageBox.warning(self, "Video açılamadı",
                                       f"Bu dosya türü desteklenmiyor: {os.path.basename(path)}")
        self._prev_video = self.video_path if self.video_ok else None
        self.video_path = path
        self.video_ok = True
        self._stop_at = None
        self.player.setSource(QUrl.fromLocalFile(path))
        self.player.pause()
        self.left_stack.setCurrentIndex(1)
        self.update_title()
        self.update_editor_state()

    def on_media_status(self, st):
        if st == QMediaPlayer.InvalidMedia:
            self.on_video_error(None, "")

    def on_video_error(self, _e, msg):
        import time
        bad = self.video_path
        # aynı hata hem errorOccurred hem InvalidMedia ile gelebilir; ikincisini yok say
        if not bad or time.monotonic() < getattr(self, "_ignore_err_until", 0):
            return
        self._ignore_err_until = time.monotonic() + 2.0
        hint = ""
        if sys.platform == "darwin" and os.path.splitext(bad)[1].lower() in (".mkv", ".webm", ".avi", ".wmv", ".flv"):
            hint = "\n\nMac'te bu video türü açılamıyor. Videoyu MP4 olarak indirip tekrar dene."
        QMessageBox.warning(self, "Video açılamadı",
                            f"Bu video oynatılamadı: {os.path.basename(bad)}" + (f"\n({msg})" if msg else "") + hint)
        prev = self._prev_video
        self._prev_video = None
        if prev and prev != bad:
            self.video_path = prev
            self.player.setSource(QUrl.fromLocalFile(prev))
            self.player.pause()
        else:
            self.video_path = None
            self.video_ok = False
            self.player.setSource(QUrl())
            self.left_stack.setCurrentIndex(0)
        self.update_title()
        self.update_editor_state()

    def has_video(self):
        return bool(self.video_path and self.video_ok)

    def seek(self, ms):
        self._stop_at = None
        self.player.setPosition(int(ms))

    def toggle_play(self):
        if not self.has_video():
            return
        self._stop_at = None
        if self.player.playbackState() == QMediaPlayer.PlayingState:
            self.player.pause()
        else:
            self.player.play()

    def toggle_mute(self):
        m = not self.audio.isMuted() if self.audio else False
        if self.audio:
            self.audio.setMuted(m)
        self.vol_btn.setIcon(self.ic["mute" if m else "vol"])

    def toggle_fullscreen(self):
        if self.isFullScreen():
            return self.exit_fullscreen()
        self._was_max = self.isMaximized()
        self.right.hide()
        self.menuBar().hide()
        self.showFullScreen()

    def exit_fullscreen(self):
        if self.isFullScreen():
            self.showMaximized() if getattr(self, "_was_max", True) else self.showNormal()
            self.right.show()
            self.menuBar().show()

    def play_line(self):
        t = self.target()
        if not t or not self.has_video():
            return
        dur = self.player.duration()
        a = max(0, t["start"] - 500)
        b = t["end"] + 500
        if dur > 0:
            b = min(dur, b)
            a = min(a, max(0, dur - 1))
        self.player.setPosition(a)
        self._stop_at = b
        self.player.play()

    def on_position(self, pos):
        if self._stop_at is not None and pos >= self._stop_at:
            self._stop_at = None
            self.player.pause()
        if not self.slider.isSliderDown():
            self.slider.setValue(pos)
        self.time_lbl.setText(f"{ms_to_srt(pos)} / {ms_to_srt(self.player.duration())}")
        idx = next((i for i, s in enumerate(self.subs) if s["start"] <= pos < s["end"]), -1)
        cur = self.subs[idx]["text"] if idx >= 0 else ""
        if self.draft and self.draft["start"] <= pos < self.draft["end"] and self.draft["text"].strip():
            cur = self.draft["text"]
        if cur != self.view.text:
            self.view.set_caption(cur)
        if idx != self._active_row:
            from PySide6.QtGui import QIcon
            for r in (self._active_row, idx):
                it = self.table.item(r, 0) if 0 <= r < self.table.rowCount() else None
                if it:
                    it.setIcon(self.ic_active if r == idx else QIcon())
            self._active_row = idx
            # yalnızca görünürlük: seçimi ve klavye odağını değiştirmez
            if idx >= 0 and self.player.playbackState() == QMediaPlayer.PlayingState \
                    and not self.table.underMouse() and not self.editor.hasFocus() \
                    and not self.input.hasFocus():
                self.table.scrollToItem(self.table.item(idx, 0), QAbstractItemView.EnsureVisible)

    # ================= belge, geri alma =================
    def set_dirty(self, v=True):
        self.dirty = v
        self.update_title()

    def update_title(self):
        name = os.path.basename(self.srt_path) if self.srt_path else (
            os.path.basename(self.video_path) if self.video_path else "")
        t = "Altyazı Editörü" + (f" — {name}" if name else "")
        self.setWindowTitle(t + (" •" if self.dirty else ""))
        if hasattr(self, "dirty_lbl"):
            self.dirty_lbl.setText("● Kaydedilmemiş değişiklikler" if self.dirty else "")

    def snapshot(self):
        self.undo_stack.append(copy.deepcopy(self.subs))
        self.undo_stack = self.undo_stack[-200:]
        self.redo_stack.clear()
        self.set_dirty(True)

    def _sig(self):
        return [(s["start"], s["end"], s["text"]) for s in sorted(self.subs, key=lambda x: x["start"])]

    def mark_saved(self):
        self._saved_sig = self._sig()
        self.set_dirty(False)

    def _restore(self, data):
        r = self.table.currentRow()
        before = {(s["start"], s["end"], s["text"]) for s in self.subs}
        self.subs = data
        self.cur = None
        self._edit_snap = False
        self.refresh()
        # kaydedilmiş hale dönüldüyse "kaydedilmemiş" uyarısı kalksın
        self.set_dirty(self._sig() != getattr(self, "_saved_sig", None))
        # geri gelen (ör. silinip geri alınan) satırı seç, yoksa önceki konumu koru
        back = next((s for s in self.subs if (s["start"], s["end"], s["text"]) not in before), None)
        if back is not None:
            self.select_sub(back, seek=False)
        elif 0 <= r < len(self.subs):
            self.select_sub(self.subs[r], seek=False)

    def undo(self):
        if self.undo_stack:
            self.redo_stack.append(copy.deepcopy(self.subs))
            self._restore(self.undo_stack.pop())

    def redo(self):
        if self.redo_stack:
            self.undo_stack.append(copy.deepcopy(self.subs))
            self._restore(self.redo_stack.pop())

    # ================= tablo =================
    def refresh(self, select=None):
        if select is None and self.cur is not None and any(s is self.cur for s in self.subs):
            select = self.cur
        self.subs.sort(key=lambda s: s["start"])
        self._prog = True
        self.table.blockSignals(True)
        self.table.setRowCount(len(self.subs))
        for i, s in enumerate(self.subs):
            vals = (f"{i + 1:02d}", ms_to_srt(s["start"]), ms_to_srt(s["end"]), s["text"].replace("\n", " "))
            for c, v in enumerate(vals):
                it = QTableWidgetItem(v)
                it.setTextAlignment((Qt.AlignLeft if c == 3 else Qt.AlignCenter) | Qt.AlignVCenter)
                if c == 3 and "\n" in s["text"]:
                    it.setToolTip(s["text"])
                self.table.setItem(i, c, it)
        self.table.clearSelection()
        self.table.blockSignals(False)
        self._active_row = -1
        if select is not None and any(s is select for s in self.subs):
            r = next(i for i, s in enumerate(self.subs) if s is select)
            self._select_row_exact(r)
        else:
            self.cur = None
        self._prog = False
        self.count_lbl.setText(f"{len(self.subs)} satır" if self.subs else "")
        self.right_stack.setCurrentIndex(1 if (self.subs or self.draft is not None) else 0)
        self.load_editor()
        self.view.text = None
        self.on_position(self.player.position())

    def select_sub(self, sub, seek=True):
        if not any(s is sub for s in self.subs):
            return
        r = next(i for i, s in enumerate(self.subs) if s is sub)
        self._prog = not seek
        self._select_row_exact(r)
        self._prog = False

    def _select_row_exact(self, r):
        """Klavye değiştiricilerinden (Ctrl/Shift) etkilenmeden tek satır seçer."""
        from PySide6.QtCore import QItemSelectionModel
        sm = self.table.selectionModel()
        idx = self.table.model().index(r, 0)
        sm.setCurrentIndex(idx, QItemSelectionModel.ClearAndSelect | QItemSelectionModel.Rows)
        self.table.scrollToItem(self.table.item(r, 0))

    def selected_rows(self):
        sm = self.table.selectionModel()
        return sorted({i.row() for i in sm.selectedRows()}) if sm else []

    def selected_row(self):
        rows = self.selected_rows()
        cur = self.table.currentRow()
        return cur if cur in rows else (rows[0] if rows else -1)

    def on_select(self):
        r = self.selected_row()
        if r < 0:
            if not self._prog:
                self.cur = None
                self.load_editor()
            return
        if self.draft is not None:
            if self.draft["text"].strip():
                self.show_toast("Taslak eklenmeden kapatıldı")
            self.draft = None
        self.cur = self.subs[r]
        self._edit_snap = False
        self.load_editor()
        if not self._prog and self.has_video():
            self.player.pause()
            self.seek(self.cur["start"])

    def on_row_clicked(self, r, _c):
        if 0 <= r < len(self.subs) and self.has_video():
            self.player.pause()
            self.seek(self.subs[r]["start"])

    # ================= düzenleyici =================
    def target(self):
        return self.draft if self.draft is not None else self.cur

    def load_editor(self, keep_err=False):
        t = self.target()
        self._loading = True
        if t is None:
            self.editor.hide()
            self.ed_hint.setVisible(bool(self.subs))
        else:
            self.ed_hint.hide()
            self.editor.show()
            if self.draft is not None:
                self.ed_title.setText("Yeni altyazı — metni yazıp “Ekle”ye bas")
            else:
                r = next((i for i, s in enumerate(self.subs) if s is t), -1)
                n = len(self.selected_rows())
                self.ed_title.setText(f"Seçili satır: {r + 1:02d}" + (f"  (+{n - 1} satır daha seçili)" if n > 1 else ""))
            self.ed_start.setText(ms_to_srt(t["start"]))
            self.ed_end.setText(ms_to_srt(t["end"]))
            self.ed_dur.setValue((t["end"] - t["start"]) / 1000)
            if self.input.toPlainText() != t["text"]:
                self.input.setPlainText(t["text"])
                self.input.moveCursor(self.input.textCursor().MoveOperation.End)
        if not keep_err:
            self.ed_err.setText("")
        self._loading = False
        self.update_editor_state()

    def update_editor_state(self):
        t = self.target()
        v = self.has_video()
        is_draft = self.draft is not None
        for bb in (self.b_start, self.b_end, self.b_play):
            bb.setEnabled(bool(t) and v)
            bb.setToolTip(bb.toolTip() if v else "Önce bir video aç")
        for a in getattr(self, "video_acts", []):
            a.setEnabled(v)
        self.b_minus.setEnabled(bool(t))
        self.b_plus.setEnabled(bool(t))
        self.b_delete.setVisible(not is_draft)
        self.draft_row.setVisible(is_draft)
        if hasattr(self, "vid_btn"):
            self.vid_btn.setEnabled(v)

    def show_err(self, msg):
        self.ed_err.setText("⚠ " + msg)
        from PySide6.QtCore import QTimer
        QTimer.singleShot(6000, lambda: self.ed_err.text().endswith(msg) and self.ed_err.setText(""))

    def apply_times(self, start, end):
        """Zamanları doğrulayıp uygular. Geçersizse eski değeri korur ve nedeni gösterir."""
        t = self.target()
        if t is None:
            return False
        if start < 0:
            self.load_editor(keep_err=True)
            self.show_err("Başlangıç 0'ın altına inemez. Eski değer korundu.")
            return False
        if end <= start:
            self.load_editor(keep_err=True)
            self.show_err("Bitiş, başlangıçtan sonra olmalı. Eski değer korundu.")
            return False
        if (start, end) == (t["start"], t["end"]):
            self.load_editor()
            return True
        if self.draft is None:
            self.snapshot()
        t["start"], t["end"] = int(start), int(end)
        if self.draft is None:
            self.refresh(select=t)
        else:
            self.load_editor()
            self.on_position(self.player.position())
        return True

    def on_time_field(self, which):
        if self._loading or self.target() is None:
            return
        t = self.target()
        le = self.ed_start if which == "start" else self.ed_end
        try:
            v = srt_to_ms(le.text())
        except ValueError:
            self.load_editor(keep_err=True)
            return self.show_err("Zamanı 00:01:04,421 biçiminde yaz. Eski değer korundu.")
        if which == "start":
            self.apply_times(v, t["end"])
        else:
            self.apply_times(t["start"], v)

    def on_dur_changed(self, sec):
        if self._loading or self.target() is None:
            return
        t = self.target()
        ms = int(round(sec * 1000))
        if self.draft is not None:
            self.default_dur = ms  # kullanıcının seçtiği süre sonraki taslaklarda da kullanılsın
        self.apply_times(t["start"], t["start"] + ms)

    def on_text_edit(self):
        if self._loading:
            return
        t = self.target()
        if t is None:
            return
        text = self.input.toPlainText()
        if self.draft is not None:
            self.draft["text"] = text
        else:
            if not self._edit_snap:
                self.snapshot()
                self._edit_snap = True
            t["text"] = text
            self.set_dirty(True)
            r = next((i for i, s in enumerate(self.subs) if s is t), -1)
            it = self.table.item(r, 3) if r >= 0 else None
            if it:
                it.setText(text.replace("\n", " "))
        self.idle_timer.start()
        if t["start"] <= self.player.position() < t["end"]:
            self.view.set_caption(text)

    def new_draft(self):
        start = self.player.position() if self.has_video() else 0
        self.draft = {"start": start, "end": start + self.default_dur, "text": ""}
        self.cur = None
        self._prog = True
        self.table.clearSelection()
        self._prog = False
        self.right_stack.setCurrentIndex(1)
        self.load_editor()
        self.input.setFocus()

    def commit_draft(self):
        if self.draft is None:
            return
        if not self.input.toPlainText().strip():
            self.input.setFocus()
            return self.show_err("Metin boş. Eklemek için önce altyazıyı yaz.")
        new = dict(self.draft)
        new["text"] = self.input.toPlainText().strip("\n")
        self.snapshot()
        self.subs.append(new)
        self.draft = None
        self.cur = new
        self.refresh(select=new)
        self.show_toast("Altyazı eklendi", undo=False)

    def cancel_draft(self):
        if self.draft is None:
            return
        self.draft = None
        self.refresh()

    def add_shortcut(self):
        """Ctrl+Enter: taslak açıksa ekler, değilse yeni taslak açar."""
        if self.draft is not None:
            self.commit_draft()
        else:
            self.new_draft()

    def set_start_now(self):
        t = self.target()
        if t is None or not self.has_video():
            return
        self.apply_times(self.player.position(), t["end"])

    def set_end_now(self):
        t = self.target()
        if t is None or not self.has_video():
            return
        self.apply_times(t["start"], self.player.position())

    def nudge(self, ms):
        if self.draft is not None:
            return self.apply_times(self.draft["start"] + ms, self.draft["end"] + ms)
        rows = [r for r in self.selected_rows() if r < len(self.subs)]
        if not rows:
            return
        if any(self.subs[r]["start"] + ms < 0 for r in rows):
            return self.show_err("Başlangıç 0'ın altına inemez. Eski değer korundu.")
        self.snapshot()
        moved = [self.subs[r] for r in rows]
        for s in moved:
            s["start"] += ms
            s["end"] += ms
        keep = self.cur if self.cur in moved else moved[0]
        self.refresh(select=keep)
        if len(moved) > 1:
            for s in moved:
                r = next(i for i, x in enumerate(self.subs) if x is s)
                from PySide6.QtCore import QItemSelectionModel
                self.table.selectionModel().select(
                    self.table.model().index(r, 0), QItemSelectionModel.Select | QItemSelectionModel.Rows)

    def edit_sub(self, row, *_):
        if not (0 <= row < len(self.subs)):
            return
        d = EditDialog(self, self.subs[row])
        while d.exec():
            try:
                new = d.result_sub()
            except ValueError as e:
                QMessageBox.warning(self, "Hata", str(e))
                continue
            self.snapshot()
            self.subs[row].update(new)
            self.refresh(select=self.subs[row])
            break

    def delete_sub(self):
        if self.draft is not None:
            return self.cancel_draft()
        rows = self.selected_rows()
        if not rows:
            return
        self.snapshot()
        first = rows[0]
        for r in reversed(rows):
            del self.subs[r]
        self.cur = None
        self.refresh()
        if self.subs:
            self.select_sub(self.subs[min(first, len(self.subs) - 1)], seek=False)
        self.show_toast("Satır silindi" if len(rows) == 1 else f"{len(rows)} satır silindi")

    # ----- bildirim -----
    def show_toast(self, text, undo=True):
        self.toast_lbl.setText(text + ("  ·" if undo else ""))
        self.toast_btn.setVisible(undo)
        self.toast.adjustSize()
        self.place_toast()
        self.toast.show()
        self.toast.raise_()
        self.toast_timer.start(6000 if undo else 2500)

    def place_toast(self):
        if not hasattr(self, "toast"):
            return
        self.toast.adjustSize()
        # video alanının alt ortası: düzenleyici düğmelerini kapatmaz
        lw = self.left_stack.mapTo(self, self.left_stack.rect().bottomLeft())
        x = lw.x() + (self.left_stack.width() - self.toast.width()) // 2
        y = lw.y() - self.toast.height() - 18
        self.toast.move(max(0, x), max(0, y))

    def shift_from_selected(self):
        r = self.table.currentRow()
        if not (0 <= r < len(self.subs)):
            return QMessageBox.information(self, "Seçim yok", "Önce kaymanın başladığı altyazıyı seç.")
        sec, ok = QInputDialog.getDouble(self, "Seçiliden sonrasını kaydır",
                                         f"{r + 1}. altyazı ve sonrası kaç saniye kaysın? (geri için eksi)",
                                         0, -3600, 3600, 2)
        if ok and sec:
            self.snapshot()
            d = int(sec * 1000)
            for s in self.subs[r:]:
                s["start"], s["end"] = max(0, s["start"] + d), max(1, s["end"] + d)
            self.refresh(self.subs[r])

    def auto_align(self):
        if not HAS_ASR:
            return
        if not self.has_video() or not self.subs:
            return QMessageBox.information(self, "Eksik", "Önce videoyu aç ve altyazıları (SRT/transkript) yükle.")
        ff = find_ffmpeg()
        if not ff:
            return QMessageBox.warning(self, "FFmpeg yok", "Bu özellik için FFmpeg gerekli.")
        if QMessageBox.question(
                self, "Otomatik eşleştir",
                "Program videoyu dinleyip her altyazıyı konuşulduğu ana oturtacak.\n"
                "Metin değişmez, sadece zamanlar düzelir.\n\n"
                "12 dakikalık video için birkaç dakika sürer. Başlasın mı?") != QMessageBox.Yes:
            return
        self.player.pause()
        prog = QProgressDialog("Hazırlanıyor…", "İptal", 0, 100, self)
        prog.setWindowTitle("Otomatik eşleştirme")
        prog.setWindowModality(Qt.WindowModal)
        prog.setMinimumDuration(0)
        prog.setMinimumWidth(420)
        prog.setValue(0)
        w = AlignWorker(self.video_path, ff)
        self._align_worker = w

        def on_prog(p, msg):
            prog.setLabelText(msg)
            prog.setValue(p)

        def on_done(words):
            prog.canceled.disconnect()
            prog.close()
            if not words:
                return QMessageBox.warning(self, "Sonuç yok", "Videoda konuşma bulunamadı.")
            new, matched = align_subs_to_words(self.subs, words)
            new, merged, ext = fix_fast_subs(new)
            self.snapshot()
            self.subs = new
            self.refresh()
            speech = sum(1 for s in new if not is_tag(s["text"]))
            QMessageBox.information(
                self, "Bitti",
                f"{matched} altyazı sesle eşleştirildi.\n"
                f"{merged} yarım cümle birleştirildi, {ext} kısa altyazı uzatıldı.\n"
                f"Toplam {len(new)} altyazı ({speech} konuşma).\n\n"
                "Beğenmezsen Ctrl+Z ile eski haline dönebilirsin.")

        def on_fail(msg):
            prog.canceled.disconnect()
            prog.close()
            QMessageBox.warning(self, "Hata", msg)

        def on_cancel():
            w.cancel = True

        w.progress.connect(on_prog)
        w.done.connect(on_done)
        w.failed.connect(on_fail)
        prog.canceled.connect(on_cancel)
        w.start()

    def fix_fast(self):
        if not self.subs:
            return
        new, merged, ext = fix_fast_subs(self.subs)
        if not merged and not ext:
            return self.statusBar().showMessage("Düzeltilecek hızlı altyazı bulunamadı.", 4000)
        self.snapshot()
        self.subs = new
        self.refresh()
        QMessageBox.information(self, "Düzeltildi",
                                f"{merged} yarım cümle birleştirildi, {ext} altyazı uzatıldı.\n"
                                "Beğenmezsen Ctrl+Z ile geri alabilirsin.")

    def shift_all(self):
        sec, ok = QInputDialog.getDouble(self, "Tümünü kaydır",
                                         "Kaç saniye? (geri almak için eksi değer)", 0, -3600, 3600, 3)
        if ok and sec:
            self.snapshot()
            d = int(sec * 1000)
            for s in self.subs:
                s["start"], s["end"] = max(0, s["start"] + d), max(1, s["end"] + d)
            self.refresh()

    # ----- stil -----
    def style_changed(self):
        self.view.font_size = self.size_spin.value()
        self.view.set_caption(self.view.text or "")

    def pick_color(self):
        c = QColorDialog.getColor(self.view.color, self, "Yazı rengi")
        if c.isValid():
            self.view.color = c
            self.style_changed()

    def pick_size(self):
        v, ok = QInputDialog.getInt(self, "Yazı boyutu", "Altyazı yazı boyutu:", self.size_spin.value(), 8, 80)
        if ok:
            self.size_spin.setValue(v)

    def update_color_btn(self):
        pass

    # ----- dosya işlemleri -----
    def save_project(self):
        if not self.project_path:
            p, _ = QFileDialog.getSaveFileName(self, "Projeyi kaydet", self.default_name(".altyazi.json"),
                                               "Altyazı projesi (*.json)")
            if not p:
                return False
            self.project_path = p
        data = {"video": self.video_path, "subs": self.subs,
                "font_size": self.size_spin.value(), "color": self.view.color.name()}
        with open(self.project_path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        self.mark_saved()
        self.statusBar().showMessage(f"Proje kaydedildi: {self.project_path}", 4000)
        return True

    def open_project(self):
        if not self.maybe_save():
            return
        p, _ = QFileDialog.getOpenFileName(self, "Proje aç", self.start_dir(), "Altyazı projesi (*.json)")
        if not p:
            return
        with open(p, encoding="utf-8") as f:
            data = json.load(f)
        self.project_path = p
        self.subs = data.get("subs", [])
        self.size_spin.setValue(data.get("font_size", 20))
        self.srt_path = None
        self.view.color = QColor(data.get("color", "#ffffff"))
        self.update_color_btn()
        if data.get("video") and os.path.exists(data["video"]):
            self.open_video(data["video"])
        else:
            QMessageBox.information(self, "Video", "Projedeki video bulunamadı, lütfen videoyu yeniden aç.")
        self.undo_stack.clear()
        self.redo_stack.clear()
        self.draft = None
        self.cur = None
        self.refresh()
        self.mark_saved()

    def start_dir(self):
        if self.srt_path and os.path.isdir(os.path.dirname(self.srt_path)):
            return os.path.dirname(self.srt_path)
        if self.video_path and os.path.isdir(os.path.dirname(self.video_path)):
            return os.path.dirname(self.video_path)
        for d in (os.path.join(os.path.expanduser("~"), "OneDrive", "Desktop"),
                  os.path.join(os.path.expanduser("~"), "Desktop")):
            if os.path.isdir(d):
                return d
        return os.path.expanduser("~")

    def default_name(self, ext):
        if ext == ".srt" and self.srt_path:
            return self.srt_path
        if self.video_path:
            return os.path.splitext(self.video_path)[0] + ext
        return "altyazi" + ext

    def export_video(self):
        if not self.has_video() or not self.subs:
            return QMessageBox.information(self, "Eksik", "Altyazılı video oluşturmak için önce video aç ve altyazı ekle.")
        ff = find_ffmpeg()
        if not ff:
            return QMessageBox.warning(self, "FFmpeg yok",
                                       "ffmpeg.exe bulunamadı. Programın yanına koy ya da kur:\n"
                                       "winget install Gyan.FFmpeg")
        out, _ = QFileDialog.getSaveFileName(self, "Videoyu kaydet", self.default_name("_altyazili.mp4"),
                                             "MP4 (*.mp4)")
        if not out:
            return
        self.player.pause()
        tmp = tempfile.mkdtemp()
        with open(os.path.join(tmp, "subs.srt"), "w", encoding="utf-8") as f:
            f.write(subs_to_srt(self.subs))
        c = self.view.color
        style = (f"FontName=Segoe UI,Bold=0,FontSize={self.size_spin.value()},"
                 f"PrimaryColour=&H00{c.blue():02X}{c.green():02X}{c.red():02X}&,"
                 "OutlineColour=&H00000000&,BackColour=&H80000000&,BorderStyle=1,Outline=1.2,Shadow=1.5,Alignment=2,MarginV=10")
        args = ["-y", "-i", self.video_path, "-vf", f"subtitles=subs.srt:force_style='{style}'",
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-c:a", "copy",
                "-progress", "pipe:1", "-nostats", out]

        dur = max(1, self.player.duration())
        prog = QProgressDialog("Altyazılı video hazırlanıyor…", "İptal", 0, 100, self)
        prog.setWindowTitle("Video çıkarılıyor")
        prog.setMinimumWidth(380)
        prog.setWindowModality(Qt.WindowModal)
        prog.setMinimumDuration(0)
        proc = QProcess(self)
        proc.setWorkingDirectory(tmp)
        err = []

        def on_out():
            for line in bytes(proc.readAllStandardOutput()).decode(errors="ignore").splitlines():
                if line.startswith("out_time_ms="):
                    try:
                        prog.setValue(min(99, int(line.split("=")[1]) // 1000 * 100 // dur))
                    except ValueError:
                        pass

        cancelled = []

        def on_cancel():
            cancelled.append(True)
            proc.kill()

        def on_done(code, _status):
            prog.canceled.disconnect()
            prog.close()
            shutil.rmtree(tmp, ignore_errors=True)
            if cancelled:
                if os.path.exists(out):
                    try:
                        os.remove(out)  # yarım kalan dosyayı bırakma
                    except OSError:
                        pass
                return
            if code == 0:
                QMessageBox.information(self, "Altyazılı video hazır", f"Video kaydedildi:\n{out}")
            else:
                QMessageBox.warning(self, "FFmpeg hatası", "".join(err)[-1500:])

        proc.readyReadStandardOutput.connect(on_out)
        proc.readyReadStandardError.connect(
            lambda: err.append(bytes(proc.readAllStandardError()).decode(errors="ignore")))
        proc.finished.connect(on_done)
        prog.canceled.connect(on_cancel)
        proc.start(ff, args)

    # ================= SRT açma / kaydetme =================
    def maybe_save(self):
        """Kaydedilmemiş değişiklik varsa sorar. Devam edilebilirse True döner."""
        if not self.dirty or not self.subs:
            return True
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Warning)
        box.setWindowTitle("Kaydedilmemiş değişiklikler")
        box.setText("Altyazılarda kaydedilmemiş değişiklikler var.")
        box.setInformativeText("Devam etmeden önce kaydetmek ister misin?")
        b_save = box.addButton("Kaydet", QMessageBox.AcceptRole)
        b_go = box.addButton("Kaydetmeden devam et", QMessageBox.DestructiveRole)
        b_cancel = box.addButton("İptal", QMessageBox.RejectRole)
        box.setDefaultButton(b_save)
        box.exec()
        if box.clickedButton() is b_save:
            return self.save_srt()
        return box.clickedButton() is b_go

    def import_srt(self, p=None):
        if not self.maybe_save():
            return
        if not p:
            p, _ = QFileDialog.getOpenFileName(self, "SRT aç", self.start_dir(), "Altyazı (*.srt);;Tümü (*)")
        if not p:
            return
        try:
            text = read_text_any(p)
            subs = srt_to_subs(text or "")
        except Exception as e:  # noqa: BLE001
            return QMessageBox.warning(self, "SRT açılamadı", f"{os.path.basename(p)} okunamadı.\n({e})")
        if not subs:
            return QMessageBox.warning(self, "SRT açılamadı",
                                       f"{os.path.basename(p)} içinde altyazı bulunamadı. Açık çalışman korunuyor.")
        self.subs = subs
        self.undo_stack.clear()
        self.redo_stack.clear()
        self.draft = None
        self.cur = None
        self.srt_path = p
        self.refresh()
        self.mark_saved()
        if self.subs:
            self.select_sub(self.subs[0], seek=False)
        self.statusBar().showMessage(f"{len(subs)} altyazı açıldı: {os.path.basename(p)}", 4000)

    def import_youtube_txt(self, p=None):
        if not p:
            p, _ = QFileDialog.getOpenFileName(self, "YouTube transkripti seç", self.start_dir(),
                                               "Metin (*.txt);;Tümü (*)")
        if not p:
            return
        subs = youtube_txt_to_subs(read_text_any(p) or "")
        if not subs:
            return QMessageBox.warning(self, "Transkript okunamadı",
                                       "Dosyada [dakika:saniye] biçiminde satır bulunamadı. Açık çalışman korunuyor.")
        if self.subs:
            box = QMessageBox(self)
            box.setWindowTitle("Mevcut altyazılar")
            box.setText("Transkript mevcut altyazıların yerine mi geçsin, sonuna mı eklensin?")
            b_rep = box.addButton("Yerine geçsin", QMessageBox.AcceptRole)
            b_app = box.addButton("Sonuna ekle", QMessageBox.AcceptRole)
            box.addButton("İptal", QMessageBox.RejectRole)
            box.exec()
            if box.clickedButton() is b_app:
                subs = self.subs + subs
            elif box.clickedButton() is not b_rep:
                return
        self.snapshot()
        self.subs = subs
        self.draft = None
        self.cur = None
        self.srt_path = None
        self.refresh()
        self.statusBar().showMessage(f"{len(subs)} altyazı içe aktarıldı.", 5000)

    def write_srt(self, p):
        try:
            with open(p, "w", encoding="utf-8-sig", newline="\n") as f:
                f.write(subs_to_srt(self.subs))
        except OSError as e:
            QMessageBox.warning(self, "Kaydedilemedi", f"Dosya yazılamadı:\n{p}\n({e})")
            return False
        self.srt_path = p
        self.mark_saved()
        self.statusBar().showMessage(f"SRT kaydedildi: {p}", 4000)
        return True

    def save_srt(self):
        if not self.subs:
            QMessageBox.information(self, "Boş", "Kaydedilecek altyazı yok.")
            return False
        if self.srt_path:
            return self.write_srt(self.srt_path)
        return self.save_srt_as()

    def save_srt_as(self):
        if not self.subs:
            QMessageBox.information(self, "Boş", "Kaydedilecek altyazı yok.")
            return False
        start = self.srt_path or self.default_name(".srt")
        p, _ = QFileDialog.getSaveFileName(self, "SRT kaydet", start, "Altyazı (*.srt)")
        if not p:
            return False
        if not p.lower().endswith(".srt"):
            p += ".srt"
        return self.write_srt(p)

    def closeEvent(self, e):
        if not getattr(self, "_force_close", False) and not self.maybe_save():
            return e.ignore()
        e.accept()

    # ================= güncelleme =================
    def follow_default_audio(self):
        """Kulaklık/AirPods takılınca ya da çıkınca sesi o anki varsayılan çıkışa yönlendir."""
        if self.audio:
            self.audio.setDevice(QMediaDevices.defaultAudioOutput())

    def show_about(self):
        dev = self.audio.device().description() if self.audio else "-"
        backend = os.environ.get("QT_MEDIA_BACKEND") or "varsayılan"
        muted = " (sessizde)" if self.audio and self.audio.isMuted() else ""
        QMessageBox.about(self, "Altyazı Editörü hakkında",
                          f"<b>Altyazı Editörü</b><br>Sürüm {APP_VERSION}<br><br>"
                          "Güncellemeler GitHub üzerinden otomatik denetlenir.<br><br>"
                          f"<span style='color:#9aabc3'>Oynatıcı: {backend}<br>"
                          f"Ses çıkışı: {dev}{muted}<br>"
                          f"Ses düzeyi: {int((self.audio.volume() if self.audio else 0) * 100)}%</span>")

    def check_updates(self, silent=True):
        if getattr(self, "_upd_worker", None) and self._upd_worker.isRunning():
            return
        if "OWNER/" in UPDATE_REPO:
            if not silent:
                QMessageBox.information(self, "Güncelleme", "Güncelleme deposu henüz ayarlanmadı.")
            return
        w = UpdateCheckWorker(self)
        self._upd_worker = w

        def on_result(info):
            from PySide6.QtCore import QSettings
            st = QSettings("AltyaziEditoru", "AltyaziEditoru")
            if not info or not updater.is_newer(info["version"], APP_VERSION):
                if not silent:
                    QMessageBox.information(self, "Güncelleme",
                                            f"En güncel sürümü kullanıyorsun ({APP_VERSION}).")
                return
            if silent and st.value("skip_version", "") == info["version"]:
                return
            self.offer_update(info)

        def on_fail(msg):
            if not silent:
                QMessageBox.warning(self, "Güncelleme denetlenemedi",
                                    "Sunucuya ulaşılamadı. İnternet bağlantını kontrol edip tekrar dene."
                                    + (f"\n\n({msg})" if msg else ""))

        w.result.connect(on_result)
        w.failed.connect(on_fail)
        w.start()

    def offer_update(self, info):
        from PySide6.QtCore import QSettings
        size = f" ({info['size'] / 1048576:.0f} MB)" if info.get("size") else ""
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Information)
        box.setWindowTitle("Yeni sürüm var")
        box.setText(f"<b>Altyazı Editörü {info['version']}</b> hazır. Şu an kullandığın: {APP_VERSION}")
        notes = info.get("notes") or ""
        box.setInformativeText(("Yenilikler:\n" + notes[:600] + "\n\n" if notes else "")
                               + f"Güncelleme indirilip kurulacak{size}, sonra program yeniden açılacak.")
        b_now = box.addButton("Şimdi güncelle", QMessageBox.AcceptRole)
        box.addButton("Sonra", QMessageBox.RejectRole)
        b_skip = box.addButton("Bu sürümü atla", QMessageBox.DestructiveRole)
        box.setDefaultButton(b_now)
        box.exec()
        if box.clickedButton() is b_skip:
            QSettings("AltyaziEditoru", "AltyaziEditoru").setValue("skip_version", info["version"])
        elif box.clickedButton() is b_now:
            self.download_update(info)

    def download_update(self, info):
        if not updater.is_frozen():
            return QMessageBox.information(self, "Güncelleme",
                                           "Kaynak koddan çalışıyorsun; güncellemeyi build.bat ile al.")
        if not self.maybe_save():
            return
        prog = QProgressDialog("Güncelleme indiriliyor…", "İptal", 0, 100, self)
        prog.setWindowTitle("Güncelleme")
        prog.setWindowModality(Qt.WindowModal)
        prog.setMinimumDuration(0)
        prog.setMinimumWidth(380)
        prog.setValue(0)
        w = UpdateDownloadWorker(info["url"])
        self._dl_worker = w

        def on_prog(got, total):
            if total:
                prog.setValue(min(99, got * 100 // total))
                prog.setLabelText(f"Güncelleme indiriliyor… {got / 1048576:.0f} / {total / 1048576:.0f} MB")

        def finish():
            prog.canceled.disconnect()
            prog.close()

        def on_done(path):
            finish()
            try:
                cmd = updater.prepare_install(path)
            except Exception as e:  # noqa: BLE001
                return QMessageBox.warning(self, "Güncelleme kurulamadı", str(e))
            QMessageBox.information(self, "Güncelleme hazır",
                                    "Program kapanıp yeni sürümle yeniden açılacak.")
            updater.launch_detached(cmd)
            self._force_close = True
            self.close()
            QApplication.processEvents()
            # Video oynatıcının kapanışı takılabiliyor; güncelleme beklemesin diye süreci hemen bitir.
            os._exit(0)

        def on_fail(msg):
            finish()
            if msg:
                QMessageBox.warning(self, "Güncelleme indirilemedi", msg)

        w.progress.connect(on_prog)
        w.done.connect(on_done)
        w.failed.connect(on_fail)
        prog.canceled.connect(lambda: setattr(w, "cancel", True))
        w.start()


if __name__ == "__main__":
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    # Qt'nin kendi pencerelerini (Evet/Hayır, dosya seç vb.) Türkçe yap
    from PySide6.QtCore import QTranslator, QLibraryInfo, QLocale
    _tr = QTranslator(app)
    if _tr.load(QLocale("tr_TR"), "qtbase", "_", QLibraryInfo.path(QLibraryInfo.TranslationsPath)):
        app.installTranslator(_tr)
    QLocale.setDefault(QLocale("tr_TR"))
    arrow = os.path.join(tempfile.gettempdir(), "altyazi_arrow.png")
    make_icon("arrow", 24, C["text"]).save(arrow)
    app.setStyleSheet(STYLE.replace("ARROW_PNG", arrow.replace("\\", "/")))
    from PySide6.QtGui import QPalette
    pal = app.palette()
    for role, col in ((QPalette.Window, C["bg"]), (QPalette.Base, C["card"]), (QPalette.Text, C["text"]),
                      (QPalette.WindowText, C["text"]), (QPalette.Button, C["btn"]),
                      (QPalette.ButtonText, C["text"]), (QPalette.Highlight, C["sel"])):
        pal.setColor(role, QColor(col))
    app.setPalette(pal)
    w = MainWindow()
    w.showMaximized()
    if len(sys.argv) > 1:
        w.open_video(sys.argv[1])
    sys.exit(app.exec())
