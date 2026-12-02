"""Snap - a fast Lightshot/Spectacle-style screenshot tool for Linux (KDE / Wayland).

Snap runs as a tiny background process with a tray icon. Your keyboard shortcut
runs this same file; if Snap is already running, the file just sends it a
one-line message and exits (no Qt import, so it is near-instant).

    main.py                  drag a region, annotate, copy or save   (default)
    main.py ocr              drag over text -> extracted text window + clipboard
    main.py qr               drag over a QR code / barcode -> decoded text
    main.py full             whole desktop, saved + copied instantly
    main.py monitor          current monitor, saved + copied instantly
    main.py window           active window, saved + copied instantly

    options:  --delay SECONDS   wait before capturing (like Spectacle's timer)
              --pointer         include the mouse pointer
              --daemon          only start the background process (autostart)

Overlay keys:  Esc = close   Enter / Ctrl+C = copy   Ctrl+S = save   Ctrl+Z = undo
"""
import argparse
import math
import os
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

SOCK = os.path.join(
    os.environ.get("XDG_RUNTIME_DIR") or tempfile.gettempdir(), "snap-screenshot.sock"
)


def _talk_to_daemon(message):
    """Send a message to a running Snap. Uses only the standard library so a
    hotkey press never pays for importing Qt. Returns True if Snap answered."""
    import socket

    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(0.5)
    try:
        s.connect(SOCK)
        s.sendall(message)
        return True
    except OSError:
        return False
    finally:
        s.close()


if __name__ == "__main__":
    _args = sys.argv[1:]
    if "--daemon" in _args:
        if _talk_to_daemon(b"ping"):  # already running, don't start a second one
            sys.exit(0)
    elif _talk_to_daemon(("snap " + " ".join(_args)).encode()):
        sys.exit(0)

# Heavy imports come AFTER the fast path above, on purpose.
from PySide6.QtCore import (  # noqa: E402
    QObject,
    QPoint,
    QPointF,
    QProcess,
    QRect,
    Qt,
    QTimer,
)
from PySide6.QtGui import (  # noqa: E402
    QColor,
    QFont,
    QGuiApplication,
    QIcon,
    QImage,
    QPainter,
    QPen,
    QPixmap,
    QPolygon,
)
from PySide6.QtNetwork import QLocalServer  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QApplication,
    QColorDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QMenu,
    QPlainTextEdit,
    QPushButton,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

ACCENT = "#3b82f6"  # blue
PANEL = "#1e1e22"
HIT = 8  # how close (in pixels) you must be to grab a resize handle
OCR_LANG = os.environ.get("SNAP_OCR_LANG", "eng")  # e.g. "eng+deu"
SHAPES = ("line", "arrow", "rect", "ellipse", "pixelate rectangle")  # tools with a start and end point
TOOLS = [
    ("pen", "Pen"),
    ("line", "Line"),
    ("arrow", "Arrow"),
    ("rect", "Box"),
    ("ellipse", "Oval"),
    ("marker", "Mark"),
    ("text", "Text"),
    ("pixelate rectangle", "Pixelate Rectangle"),
]
MODE_FLAGS = {"full": "-f", "monitor": "-m", "window": "-a"}
HANDLE_CURSORS = {
    "tl": Qt.SizeFDiagCursor,
    "br": Qt.SizeFDiagCursor,
    "tr": Qt.SizeBDiagCursor,
    "bl": Qt.SizeBDiagCursor,
    "t": Qt.SizeVerCursor,
    "b": Qt.SizeVerCursor,
    "l": Qt.SizeHorCursor,
    "r": Qt.SizeHorCursor,
}


def parse_args(tokens):
    ap = argparse.ArgumentParser(prog="main.py", description="Snap screenshot tool")
    ap.add_argument(
        "mode",
        nargs="?",
        default="region",
        choices=["region", "ocr", "qr", "full", "monitor", "window"],
    )
    ap.add_argument("--delay", type=float, default=0.0, help="seconds to wait first")
    ap.add_argument("--pointer", action="store_true", help="include the mouse pointer")
    ap.add_argument("--daemon", action="store_true", help="only start the background process")
    return ap.parse_args(tokens)


def scratch_dir():
    """Fast in-memory folder for temporary images."""
    return "/dev/shm" if os.path.isdir("/dev/shm") else tempfile.gettempdir()


def screenshots_dir():
    folder = Path.home() / "Pictures" / "Screenshots"
    folder.mkdir(parents=True, exist_ok=True)
    return folder



def spectacle_cmd(flag, pointer, path):
    """Run spectacle once in the background. Returns True on success."""
    cmd = ["spectacle", "-b", "-n", flag] + (["-p"] if pointer else []) + ["-o", path]
    try:
        subprocess.run(
            cmd,
            check=True,
            timeout=20,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return True
    except (OSError, subprocess.SubprocessError):
        return False


_formats = ["bmp", "png"]


def run_spectacle(flag="-f", pointer=False):
    """Capture into memory-backed temp storage. Returns a QPixmap."""
    global _formats
    for ext in list(_formats):
        path = os.path.join(scratch_dir(), f"snap_capture.{ext}")
        if os.path.exists(path):
            os.remove(path)  
        if not spectacle_cmd(flag, pointer, path):
            continue
        pixmap = QPixmap(path)
        try:
            os.remove(path)
        except OSError:
            pass
        if not pixmap.isNull():
            _formats = [ext]  
            return pixmap
    return QPixmap()


def grab_screens(pointer=False):
    """Return [(QScreen, QPixmap), ...] with one screenshot per monitor."""
    screens = QGuiApplication.screens()
    full = run_spectacle("-f", pointer)

    if not full.isNull():
        desktop = screens[0].geometry()
        for s in screens[1:]:
            desktop = desktop.united(s.geometry())
        rx = full.width() / desktop.width()
        ry = full.height() / desktop.height()
        print(
            f"[snap] capture {full.width()}x{full.height()}, "
            f"desktop {desktop.width()}x{desktop.height()}, scale {rx:.2f}"
        )
        result = []
        for s in screens:
            g = s.geometry()
            crop = QRect(
                round((g.x() - desktop.x()) * rx),
                round((g.y() - desktop.y()) * ry),
                round(g.width() * rx),
                round(g.height() * ry),
            )
            result.append((s, full.copy(crop)))
        return result

    # Fallback (works on X11 sessions only)
    return [(s, s.grabWindow(0)) for s in screens]


class Overlay(QWidget):
    def __init__(self, shot, screen, ctl, auto=None):
        super().__init__()
        self.ctl = ctl
        self.shot = shot  
        self.auto = auto  
        self.hint = {
            "ocr": "Drag over the text you want to extract",
            "qr": "Drag over the QR code or barcode",
        }.get(auto, "")

        ratio = shot.width() / screen.geometry().width()
        self.bright = shot.copy()
        self.dim = shot.copy()
        p = QPainter(self.dim)
        p.fillRect(self.dim.rect(), QColor(0, 0, 0, 130))
        p.end()
        self.bright.setDevicePixelRatio(ratio)
        self.dim.setDevicePixelRatio(ratio)

        self.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.setCursor(Qt.CrossCursor)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)

        self.sel = QRect()  
        self.mode = None  
        self.origin = QPoint()  
        self.orig_sel = QRect()
        self.handle = None 
        self.tool = None
        self.color = QColor("#ff3b30")
        self.annotations = []

        self.build_toolbar()

    def reset(self):
        self.sel = QRect()
        self.mode = None
        self.tool = None
        self.annotations.clear()
        for btn in self.tool_buttons.values():
            btn.setChecked(False)
        self.toolbar.hide()
        self.update()


    def build_toolbar(self):
        self.toolbar = QFrame(self)
        self.toolbar.setObjectName("bar")
        self.toolbar.setAttribute(Qt.WA_NoMousePropagation)
        self.toolbar.setCursor(Qt.ArrowCursor)
        self.toolbar.setStyleSheet(
            f"""
            QFrame#bar {{ background: {PANEL}; border: 1px solid #3a3a42; }}
            QPushButton {{ background: transparent; color: #e6e6ea;
                           border: none; padding: 6px 9px; }}
            QPushButton:hover {{ background: #2c2c33; }}
            QPushButton:checked {{ background: {ACCENT}; color: white; }}
            """
        )
        row = QHBoxLayout(self.toolbar)
        row.setContentsMargins(4, 4, 4, 4)
        row.setSpacing(2)

        self.tool_buttons = {}
        for name, label in TOOLS:
            btn = self.make_button(
                label, lambda _=False, n=name: self.set_tool(n), checkable=True
            )
            self.tool_buttons[name] = btn
            row.addWidget(btn)

        self.color_btn = self.make_button("Color", lambda _=False: self.pick_color())
        row.addWidget(self.color_btn)
        self.update_color_button()

        actions = [
            ("Undo", self.undo),
            ("OCR", self.run_ocr),
            ("QR", self.run_qr),
            ("Copy", self.copy_to_clipboard),
            ("Save", self.save_to_file),
            ("\u2715", self.ctl.close_all),
        ]
        for label, fn in actions:
            row.addWidget(self.make_button(label, lambda _=False, f=fn: f()))

        self.toolbar.hide()

    def make_button(self, text, handler, checkable=False):
        btn = QPushButton(text)
        btn.setCheckable(checkable)
        btn.setFocusPolicy(Qt.NoFocus)  # keep keyboard shortcuts working
        btn.clicked.connect(handler)
        return btn

    def update_color_button(self):
        self.color_btn.setStyleSheet(f"border-bottom: 3px solid {self.color.name()};")

    def place_toolbar(self):
        tb = self.toolbar
        tb.adjustSize()
        x = self.sel.right() - tb.width()
        y = self.sel.bottom() + 8
        if y + tb.height() > self.height():
            y = self.sel.top() - tb.height() - 8
        if y < 0:
            y = self.sel.bottom() - tb.height() - 8
        x = max(8, min(x, self.width() - tb.width() - 8))
        tb.move(x, y)
        tb.show()
        tb.raise_()

    def set_tool(self, name):
        self.tool = None if self.tool == name else name
        for n, btn in self.tool_buttons.items():
            btn.setChecked(n == self.tool)

    def pick_color(self):
        color = QColorDialog.getColor(self.color, self, "Pick a color")
        if color.isValid():
            self.color = color
            self.update_color_button()

    def undo(self):
        if self.annotations:
            self.annotations.pop()
            self.update()


    def has_sel(self):
        return self.sel.width() > 1 and self.sel.height() > 1

    def scale(self):
        return self.shot.width() / self.width(), self.shot.height() / self.height()

    def to_shot_rect(self, r):
        sx, sy = self.scale()
        return QRect(
            round(r.x() * sx),
            round(r.y() * sy),
            round(r.width() * sx),
            round(r.height() * sy),
        )

    def refresh(self, *rects):
        area = QRect()
        for r in rects:
            if not r.isNull():
                area = area.united(r)
        if not area.isNull():
            self.update(area.adjusted(-12, -34, 90, 12))

    def handle_points(self):
        r = self.sel
        cx, cy = r.center().x(), r.center().y()
        return {
            "tl": r.topLeft(),
            "t": QPoint(cx, r.top()),
            "tr": r.topRight(),
            "r": QPoint(r.right(), cy),
            "br": r.bottomRight(),
            "b": QPoint(cx, r.bottom()),
            "bl": r.bottomLeft(),
            "l": QPoint(r.left(), cy),
        }

    def handle_at(self, pos):
        if not self.has_sel():
            return None
        for name, pt in self.handle_points().items():
            if abs(pos.x() - pt.x()) <= HIT and abs(pos.y() - pt.y()) <= HIT:
                return name
        return None

    def update_cursor(self, pos):
        if not self.has_sel():
            self.setCursor(Qt.CrossCursor)
            return
        h = self.handle_at(pos)
        if h:
            self.setCursor(HANDLE_CURSORS[h])
        elif self.sel.contains(pos):
            self.setCursor(Qt.CrossCursor if self.tool else Qt.SizeAllCursor)
        else:
            self.setCursor(Qt.CrossCursor)


    def enterEvent(self, event):
        if not self.isActiveWindow():
            self.activateWindow()
            self.setFocus()

    def mousePressEvent(self, e):
        if e.button() != Qt.LeftButton:
            return
        pos = e.position().toPoint()
        self.origin = pos

        if self.has_sel():
            h = self.handle_at(pos)
            if h:
                self.mode, self.handle = "resizing", h
                self.orig_sel = QRect(self.sel)
                self.toolbar.hide()
                return
            if self.tool and self.sel.contains(pos):
                self.begin_annotation(pos)
                return
            if self.sel.contains(pos):
                self.mode = "moving"
                self.orig_sel = QRect(self.sel)
                self.toolbar.hide()
                return

        self.ctl.clear_others(self)
        self.sel = QRect(pos, pos)
        self.mode = "selecting"
        self.annotations.clear()
        self.tool = None
        for btn in self.tool_buttons.values():
            btn.setChecked(False)
        self.toolbar.hide()
        self.update()

    def mouseMoveEvent(self, e):
        pos = e.position().toPoint()
        old = QRect(self.sel)

        if self.mode == "selecting":
            self.sel = QRect(self.origin, pos).normalized()
            self.refresh(old, self.sel)

        elif self.mode == "moving":
            r = QRect(self.orig_sel)
            r.translate(pos - self.origin)
            r.moveLeft(max(0, min(r.left(), self.width() - r.width())))
            r.moveTop(max(0, min(r.top(), self.height() - r.height())))
            self.sel = r
            self.refresh(old, self.sel)

        elif self.mode == "resizing":
            o = self.orig_sel
            left, top, right, bottom = o.left(), o.top(), o.right(), o.bottom()
            if "l" in self.handle:
                left = pos.x()
            if "r" in self.handle:
                right = pos.x()
            if "t" in self.handle:
                top = pos.y()
            if "b" in self.handle:
                bottom = pos.y()
            self.sel = QRect(QPoint(left, top), QPoint(right, bottom)).normalized()
            self.refresh(old, self.sel)

        elif self.mode == "drawing":
            self.update_annotation(pos)
            self.refresh(self.sel)

        else:
            self.update_cursor(pos)

    def mouseReleaseEvent(self, e):
        if e.button() != Qt.LeftButton:
            return
        if self.mode == "selecting" and (
            self.sel.width() < 5 or self.sel.height() < 5
        ):
            self.sel = QRect()  # a plain click, not a drag

        if self.mode == "selecting" and self.auto and self.has_sel():
            self.mode = None
            if self.auto == "ocr":
                self.run_ocr()
            else:
                self.run_qr()
            return

        if self.mode is not None and self.has_sel():
            self.place_toolbar()
        self.mode = None
        self.update()


    def begin_annotation(self, pos):
        if self.tool == "text":
            text, ok = QInputDialog.getText(self, "Add text", "Text:")
            if ok and text.strip():
                self.annotations.append(
                    {
                        "tool": "text",
                        "color": QColor(self.color),
                        "points": [pos],
                        "text": text,
                    }
                )
            self.update()
            return

        points = [pos, pos] if self.tool in SHAPES else [pos]
        self.annotations.append(
            {"tool": self.tool, "color": QColor(self.color), "points": points}
        )
        self.mode = "drawing"

    def update_annotation(self, pos):
        a = self.annotations[-1]
        if a["tool"] in ("pen", "marker"):
            a["points"].append(pos)
        else:
            a["points"][1] = pos 

    def draw_annotation(self, p, a):
        """Draw one annotation. Used for BOTH the live overlay and the final image."""
        tool, color, pts = a["tool"], a["color"], a["points"]
        p.setBrush(Qt.NoBrush)

        if tool == "pen":
            p.setPen(QPen(color, 3, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            if len(pts) == 1:
                p.drawPoint(pts[0])
            else:
                p.drawPolyline(QPolygon(pts))

        elif tool == "marker":
            soft = QColor(color)
            soft.setAlpha(110)
            p.setPen(QPen(soft, 20, Qt.SolidLine, Qt.FlatCap, Qt.RoundJoin))
            if len(pts) > 1:
                p.drawPolyline(QPolygon(pts))

        elif tool == "line":
            p.setPen(QPen(color, 3, Qt.SolidLine, Qt.RoundCap))
            p.drawLine(pts[0], pts[1])

        elif tool == "rect":
            p.setPen(QPen(color, 3, Qt.SolidLine, Qt.SquareCap, Qt.MiterJoin))
            p.drawRect(QRect(pts[0], pts[1]).normalized())

        elif tool == "ellipse":
            p.setPen(QPen(color, 3))
            p.drawEllipse(QRect(pts[0], pts[1]).normalized())

        elif tool == "pixelate rectangle":
            rect = QRect(pts[0], pts[1]).normalized()
            src = self.to_shot_rect(rect).intersected(self.shot.rect())
            if src.width() > 1 and src.height() > 1:
                small = self.shot.copy(src).scaled(
                    max(1, src.width() // 12),
                    max(1, src.height() // 12),
                    Qt.IgnoreAspectRatio,
                    Qt.SmoothTransformation,
                )
                p.drawPixmap(rect, small) 
        elif tool == "arrow":
            p.setPen(QPen(color, 3, Qt.SolidLine, Qt.RoundCap))
            a_pt, b_pt = QPointF(pts[0]), QPointF(pts[1])
            p.drawLine(a_pt, b_pt)
            angle = math.atan2(b_pt.y() - a_pt.y(), b_pt.x() - a_pt.x())
            for turn in (math.radians(150), math.radians(-150)):
                tip = QPointF(
                    b_pt.x() + 16 * math.cos(angle + turn),
                    b_pt.y() + 16 * math.sin(angle + turn),
                )
                p.drawLine(b_pt, tip)

        elif tool == "text":
            font = QFont()
            font.setPixelSize(22)
            font.setBold(True)
            p.setFont(font)
            p.setPen(color)
            p.drawText(pts[0], a["text"])

    # paint

    def draw_hint(self, p):
        p.setFont(QFont())
        width = p.fontMetrics().horizontalAdvance(self.hint) + 24
        box = QRect((self.width() - width) // 2, 40, width, 30)
        p.fillRect(box, QColor(PANEL))
        p.setPen(QPen(QColor(ACCENT), 1))
        p.drawRect(box)
        p.setPen(QColor("white"))
        p.drawText(box, Qt.AlignCenter, self.hint)

    def paintEvent(self, event):
        p = QPainter(self)
        p.drawPixmap(0, 0, self.dim) 
        if not self.has_sel():
            if self.hint:
                self.draw_hint(p)
            return

        p.save()
        p.setClipRect(self.sel)
        p.drawPixmap(0, 0, self.bright)
        p.setRenderHint(QPainter.Antialiasing)
        for a in self.annotations:
            self.draw_annotation(p, a)
        p.restore()

        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor(ACCENT), 1))
        p.drawRect(self.sel)
        p.setBrush(QColor(ACCENT))
        p.setPen(Qt.NoPen)
        for pt in self.handle_points().values():
            p.drawRect(pt.x() - 3, pt.y() - 3, 6, 6)

        sx, sy = self.scale()
        label = f"{round(self.sel.width() * sx)} \u00d7 {round(self.sel.height() * sy)}"
        p.setFont(QFont())
        width = p.fontMetrics().horizontalAdvance(label) + 12
        y = self.sel.top() - 24 if self.sel.top() > 28 else self.sel.top() + 6
        box = QRect(self.sel.left(), y, width, 18)
        p.fillRect(box, QColor(PANEL))
        p.setPen(QColor("white"))
        p.drawText(box, Qt.AlignCenter, label)

    def raw_crop(self):
        """The selected area of the ORIGINAL screenshot, no annotations."""
        return self.shot.copy(self.to_shot_rect(self.sel))

    def render_result(self):
        """The selected area with annotations drawn on top."""
        sx, sy = self.scale()
        out = self.raw_crop()
        p = QPainter(out)
        p.setRenderHint(QPainter.Antialiasing)
        p.scale(sx, sy)
        p.translate(-self.sel.x(), -self.sel.y())
        for a in self.annotations:
            self.draw_annotation(p, a)
        p.end()
        return out

    def copy_to_clipboard(self):
        if not self.has_sel():
            return
        self.ctl.copy_image(self.render_result())
        self.ctl.close_all()

    def save_to_file(self):
        if not self.has_sel():
            return
        default = str(
            screenshots_dir() / datetime.now().strftime("Snap_%Y-%m-%d_%H-%M-%S.png")
        )
        path, _ = QFileDialog.getSaveFileName(
            self, "Save screenshot", default, "PNG (*.png);;JPG (*.jpg)"
        )
        if not path:
            return
        if not path.lower().endswith((".png", ".jpg", ".jpeg")):
            path += ".png"
        self.render_result().save(path)
        self.ctl.notify(f"Saved {Path(path).name}")
        self.ctl.close_all()

    def run_ocr(self):
        if not self.has_sel():
            return
        self.ctl.extract_text(self.raw_crop())
        self.ctl.close_all()

    def run_qr(self):
        if not self.has_sel():
            return
        self.ctl.scan_codes(self.raw_crop())
        self.ctl.close_all()

    def keyPressEvent(self, e):
        key = e.key()
        ctrl = bool(e.modifiers() & Qt.ControlModifier)
        if key == Qt.Key_Escape:
            self.ctl.close_all()
        elif key in (Qt.Key_Return, Qt.Key_Enter) or (ctrl and key == Qt.Key_C):
            self.copy_to_clipboard()
        elif ctrl and key == Qt.Key_S:
            self.save_to_file()
        elif ctrl and key == Qt.Key_Z:
            self.undo()


class ResultWindow(QWidget):
    def __init__(self, title, text):
        super().__init__()
        self.setWindowTitle(f"Snap - {title}")
        self.resize(560, 360)
        self.setStyleSheet(
            f"""
            QWidget {{ background: {PANEL}; color: #e6e6ea; }}
            QPlainTextEdit {{ background: #16161a; border: 1px solid #3a3a42; }}
            QPushButton {{ background: #2c2c33; border: none; padding: 8px 18px; }}
            QPushButton:hover {{ background: #383842; }}
            QPushButton#primary {{ background: {ACCENT}; color: white; }}
            """
        )
        layout = QVBoxLayout(self)
        self.edit = QPlainTextEdit(text)  # editable, so you can fix OCR mistakes
        layout.addWidget(self.edit)

        row = QHBoxLayout()
        row.addStretch(1)
        close_btn = QPushButton("Close")
        close_btn.clicked.connect(self.close)
        copy_btn = QPushButton("Copy")
        copy_btn.setObjectName("primary")
        copy_btn.clicked.connect(self.copy_text)
        row.addWidget(close_btn)
        row.addWidget(copy_btn)
        layout.addLayout(row)

    def copy_text(self):
        QGuiApplication.clipboard().setText(self.edit.toPlainText())

    def keyPressEvent(self, e):
        if e.key() == Qt.Key_Escape:
            self.close()
        else:
            super().keyPressEvent(e)



def make_icon():
    pm = QPixmap(64, 64)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.fillRect(4, 4, 56, 56, QColor(ACCENT))
    p.setPen(QColor("white"))
    font = QFont()
    font.setPixelSize(40)
    font.setBold(True)
    p.setFont(font)
    p.drawText(pm.rect(), Qt.AlignCenter, "S")
    p.end()
    return QIcon(pm)


class Snap(QObject):
    def __init__(self):
        super().__init__()
        self.overlays = []
        self.results = []
        self.tray = None
        self.menu = None

        # Listen for "capture now" messages from the hotkey command
        self.server = QLocalServer(self)
        self.server.setSocketOptions(QLocalServer.UserAccessOption)
        QLocalServer.removeServer(SOCK)  # clear a stale socket from a crash
        if not self.server.listen(SOCK):
            raise RuntimeError(f"Could not listen on {SOCK}")
        self.server.newConnection.connect(self.on_connection)

        self.setup_tray()


    def setup_tray(self):
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        self.tray = QSystemTrayIcon(make_icon(), self)
        self.menu = QMenu()
        entries = [
            ("Capture region", "region", 0.4),
            ("Extract text (OCR)", "ocr", 0.4),
            ("Scan QR code", "qr", 0.4),
            ("Full screen", "full", 0.6),
            ("Current monitor", "monitor", 0.6),
            ("Active window (3 s)", "window", 3.0),
        ]
        for label, mode, delay in entries:
            action = self.menu.addAction(label)
            action.triggered.connect(
                lambda _=False, m=mode, d=delay: self.request([m, "--delay", str(d)])
            )
        self.menu.addSeparator()
        self.menu.addAction("Quit Snap").triggered.connect(QApplication.quit)
        self.tray.setContextMenu(self.menu)
        self.tray.setToolTip("Snap")
        self.tray.activated.connect(self.on_tray_clicked)
        self.tray.show()

    def on_tray_clicked(self, reason):
        if reason == QSystemTrayIcon.Trigger:
            self.request(["region", "--delay", "0.25"])

    def on_connection(self):
        sock = self.server.nextPendingConnection()
        if sock is None:
            return

        def on_data():
            data = bytes(sock.readAll()).decode("utf-8", "replace")
            sock.disconnectFromServer()
            sock.deleteLater()
            tokens = data.split()
            if tokens and tokens[0] == "snap":
                self.request(tokens[1:])

        sock.readyRead.connect(on_data)
        if sock.bytesAvailable():
            on_data()

    def request(self, tokens):
        try:
            args = parse_args(tokens)
        except SystemExit: 
            args = parse_args([])
        QTimer.singleShot(int(args.delay * 1000), lambda: self.capture(args))

    def capture(self, args):
        if self.overlays:
            return  
        if args.mode in ("region", "ocr", "qr"):
            auto = args.mode if args.mode in ("ocr", "qr") else None
            self.show_overlays(args.pointer, auto)
        else:
            self.instant_capture(args.mode, args.pointer)

    def show_overlays(self, pointer, auto):
        t0 = time.perf_counter()
        shots = grab_screens(pointer)
        t1 = time.perf_counter()

        primary = QGuiApplication.primaryScreen()
        shots.sort(key=lambda item: item[0] == primary)

        for screen, pixmap in shots:
            if pixmap.isNull():
                continue
            ov = Overlay(pixmap, screen, self, auto)
            ov.setScreen(screen)  # wayland
            ov.setGeometry(screen.geometry())  #x11
            ov.showFullScreen()
            self.overlays.append(ov)

        if self.overlays:
            last = self.overlays[-1]
            last.activateWindow()
            last.raise_()
            last.setFocus()
        else:
            self.notify("Capture failed - is spectacle installed?")

        t2 = time.perf_counter()
        print(
            f"[snap] capture {1000 * (t1 - t0):.0f} ms, "
            f"overlays {1000 * (t2 - t1):.0f} ms, total {1000 * (t2 - t0):.0f} ms"
        )

    def instant_capture(self, mode, pointer):
        t0 = time.perf_counter()
        name = datetime.now().strftime("Snap_%Y-%m-%d_%H-%M-%S.png")
        path = str(screenshots_dir() / name)
        if not spectacle_cmd(MODE_FLAGS[mode], pointer, path) or not os.path.exists(path):
            self.notify("Capture failed - is spectacle installed?")
            return
        self.copy_file_image(path)
        self.notify(f"Saved and copied: {name}")

    def clear_others(self, keep):
        for ov in self.overlays:
            if ov is not keep:
                ov.reset()

    def close_all(self):
        overlays, self.overlays = self.overlays, []
        for ov in overlays:
            ov.hide()
            ov.deleteLater()

    def copy_image(self, pixmap):
        QGuiApplication.clipboard().setImage(pixmap.toImage())
        print(f"[snap] copied {pixmap.width()}x{pixmap.height()} to clipboard")
        self.notify("Copied to clipboard")

    def copy_file_image(self, path):
        """Background copy (no focused window). Prefers wl-copy if installed."""
        if shutil.which("wl-copy"):
            try:
                with open(path, "rb") as f:
                    subprocess.run(
                        ["wl-copy", "--type", "image/png"],
                        stdin=f,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=5,
                        check=True,
                    )
                return
            except (OSError, subprocess.SubprocessError):
                pass
        QGuiApplication.clipboard().setImage(QImage(path))

    def copy_text(self, text):
        if shutil.which("wl-copy"):
            try:
                subprocess.run(
                    ["wl-copy"],
                    input=text.encode("utf-8"),
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=5,
                    check=True,
                )
                return
            except (OSError, subprocess.SubprocessError):
                pass
        QGuiApplication.clipboard().setText(text)

    # text extracting but like its kinda ass

    def extract_text(self, pixmap):
        img = pixmap.toImage()
        if img.width() < 1600:
            img = img.scaled(
                img.width() * 2, img.height() * 2, Qt.KeepAspectRatio, Qt.SmoothTransformation
            )
        probe = img.scaled(32, 32, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
        mean = sum(probe.pixelColor(x, y).value() for x in range(32) for y in range(32)) / 1024
        if mean < 110:
            img.invertPixels()
        self.run_scanner(
            img,
            ["tesseract", "{img}", "stdout", "-l", OCR_LANG],
            "Text",
            "sudo apt install tesseract-ocr",
        )

    def scan_codes(self, pixmap):
        self.run_scanner(
            pixmap.toImage(),
            ["zbarimg", "--quiet", "--raw", "{img}"],
            "Code",
            "sudo apt install zbar-tools",
        )

    def run_scanner(self, image, cmd, title, install_hint):
        path = os.path.join(scratch_dir(), f"snap_scan_{os.getpid()}_{int(time.time() * 1000)}.png")
        image.save(path, "PNG")
        cmd = [part.replace("{img}", path) for part in cmd]
        proc = QProcess(self)

        def cleanup():
            try:
                os.remove(path)
            except OSError:
                pass
            proc.deleteLater()

        def on_done(code, status):
            out = bytes(proc.readAllStandardOutput()).decode("utf-8", "replace").strip()
            cleanup()
            if out:
                self.show_result(title, out)
            else:
                self.notify(f"{title}: nothing found")

        def on_error(err):
            if err == QProcess.FailedToStart:
                cleanup()
                msg = f"'{cmd[0]}' is not installed. Run: {install_hint}"
                self.notify(msg)

        proc.finished.connect(on_done)
        proc.errorOccurred.connect(on_error)
        proc.start(cmd[0], cmd[1:])

    def show_result(self, title, text):
        self.copy_text(text)  # copy straight away; the window also has a Copy button
        window = ResultWindow(title, text)
        self.results = [w for w in self.results if w.isVisible()] + [window]
        window.show()
        window.raise_()
        window.activateWindow()
        self.notify(f"{title} copied to clipboard")

    def notify(self, text):
        if self.tray:
            self.tray.showMessage("Snap", text, QSystemTrayIcon.Information, 2000)


def main():
    args = parse_args(sys.argv[1:])
    app = QApplication(sys.argv[:1])
    app.setQuitOnLastWindowClosed(False)  # we are a background process
    snap = Snap()
    if not args.daemon:
        QTimer.singleShot(0, lambda: snap.request(sys.argv[1:]))  # started by a hotkey
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())