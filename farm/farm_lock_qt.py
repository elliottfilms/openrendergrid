"""Qt lock-screen overlay for a farm machine (run through Houdini's bundled PySide6, see bin/farm-lock).

It is a *deterrent*, not a security boundary: it covers the screen with the farm's live status so nobody
sits down and disturbs a render. Real access control stays with the operating system login.
  - Shows the same live panel as `farm-beacon live` (what this machine renders, workload split).
  - 'Identify all' flashes the machine name INSIDE the lock; 'Show live' returns to the live view.
    (the dashboard writes ~/.farm/cmd/<host>; the lock polls it, so the buttons work while locked)
  - Unlock: dashboard / `farm-lock unlock`, or the on-screen Unlock button (asks for the PIN if one is set).
  - Bypass hardening (X11): one cover window per monitor, the window manager is bypassed (no Alt+Tab / Super / minimise / move),
    the keyboard is grabbed while locked, Alt+F4 / Esc / close are ignored, a watchdog (farm-heartbeat) restarts the overlay if it is killed,
    and without a PIN the on-screen button must be held for 2 s (so a stray click cannot unlock, but you can never be locked out at the machine).
  - Safety: the grab is dropped the moment the flag disappears, the PIN prompt, or MAX_HOURS expiry; Ctrl+Alt+F-keys (VT switch) always work.
"""
import os, sys, json, time, socket, hashlib
from PySide6 import QtCore, QtGui, QtWidgets

ME = socket.gethostname().split(".")[0]
FARM = os.path.expanduser("~/.farm")
FLAG, CMD, STATE, PINF = (f"{FARM}/lock/{ME}", f"{FARM}/cmd/{ME}", f"{FARM}/state.json", f"{FARM}/lock_pin")
MAX_HOURS = float(os.environ.get("FARM_LOCK_MAX_HOURS", "12"))
FONT = "sans-serif"


def wflags():
    f = QtCore.Qt.FramelessWindowHint | QtCore.Qt.WindowStaysOnTopHint | QtCore.Qt.Tool
    if QtWidgets.QApplication.platformName() == "xcb": f |= QtCore.Qt.X11BypassWindowManagerHint   # WM cannot minimise / move / alt-tab away
    return f


BG, FG, DIM, BLUE, GREEN, CARD = "#111114", "#f5f5f7", "#9a9aa3", "#0a84ff", "#30d158", "#1c1c21"
COLORS = [BLUE, "#bf5af2", "#ff9f0a", "#ff453a", GREEN]


def pin_ok(text):
    """PIN is stored as salted sha256 (farm-lock setpin). No PIN file = the button just unlocks."""
    try: salt, digest = open(PINF).read().split()
    except Exception: return True
    return hashlib.sha256((salt + text).encode()).hexdigest() == digest


def has_pin(): return os.path.exists(PINF)


def read_state():
    try:
        s = json.load(open(STATE))
        return s if time.time() - s.get("ts", 0) <= 30 else None
    except Exception: return None


class Split(QtWidgets.QWidget):
    def __init__(self): super().__init__(); self.setFixedHeight(34); self.parts = []
    def paintEvent(self, e):
        p = QtGui.QPainter(self); p.fillRect(self.rect(), QtGui.QColor(CARD)); x = 0
        for frac, col in self.parts:
            w = self.width() * frac; p.fillRect(QtCore.QRectF(x, 0, w, self.height()), QtGui.QColor(col)); x += w


class Lock(QtWidgets.QWidget):
    def __init__(self):
        super().__init__()
        self.t0, self.flash_until, self.asking = time.time(), 0, False
        self.allow_close = False; self.covers = []
        self.setWindowFlags(wflags())
        self.setStyleSheet(f"background:{BG};color:{FG};font-family:'{FONT}',sans-serif;")
        lay = QtWidgets.QVBoxLayout(self); lay.setContentsMargins(0, 0, 0, 0)
        self.stack = QtWidgets.QStackedLayout(); lay.addLayout(self.stack)
        # --- live page
        live = QtWidgets.QWidget(); self.stack.addWidget(live)
        v = QtWidgets.QVBoxLayout(live); v.setAlignment(QtCore.Qt.AlignCenter)
        box = QtWidgets.QWidget(); box.setFixedWidth(900); v.addWidget(box); b = QtWidgets.QVBoxLayout(box)
        self.lbl = {}
        for k, size, bold, col in (("lock", 15, False, DIM), ("name", 72, True, FG), ("state", 18, False, DIM),
                                   ("job", 30, True, FG), ("frames", 20, False, BLUE), ("pct", 15, False, DIM)):
            l = QtWidgets.QLabel(""); f = l.font(); f.setPointSize(size); f.setBold(bold); l.setFont(f)
            l.setStyleSheet(f"color:{col};"); l.setWordWrap(True); b.addWidget(l); self.lbl[k] = l
        self.bar = QtWidgets.QProgressBar(); self.bar.setTextVisible(False); self.bar.setFixedHeight(22)
        self.bar.setStyleSheet(f"QProgressBar{{background:{CARD};border:0;border-radius:11px}}QProgressBar::chunk{{background:{BLUE};border-radius:11px}}")
        b.addWidget(self.bar)
        t = QtWidgets.QLabel("WORKLOAD SPLIT"); t.setStyleSheet(f"color:{DIM};font-weight:bold;margin-top:18px"); b.addWidget(t)
        self.split = Split(); b.addWidget(self.split)
        self.legend = QtWidgets.QLabel(""); self.legend.setStyleSheet(f"color:{FG};font-size:14pt"); b.addWidget(self.legend)
        self.btn = QtWidgets.QPushButton("Unlock"); self.btn.setFixedWidth(200); self.btn.setFocusPolicy(QtCore.Qt.NoFocus); self.btn.clicked.connect(self.ask_unlock)
        self.hold = QtCore.QTimer(self); self.hold.setSingleShot(True); self.hold.timeout.connect(self.hold_done)   # no PIN: the button must be HELD, so a stray click never unlocks
        self.btn.pressed.connect(lambda: None if has_pin() or time.time() - self.t0 < 3 else self.hold.start(2000)); self.btn.released.connect(self.hold.stop)
        self.btn.setStyleSheet(f"QPushButton{{background:{CARD};color:{FG};border:1px solid #333;border-radius:10px;padding:10px;font-size:14pt}}QPushButton:hover{{background:#26262c}}")
        b.addSpacing(24); b.addWidget(self.btn, alignment=QtCore.Qt.AlignHCenter)
        self.hint = QtWidgets.QLabel("Hold the button for 2 seconds, or unlock from the farm dashboard"); self.hint.setStyleSheet(f"color:{DIM};font-size:12pt"); self.hint.setAlignment(QtCore.Qt.AlignHCenter); b.addWidget(self.hint)
        # --- identify page
        ident = QtWidgets.QWidget(); ident.setStyleSheet(f"background:{BLUE};"); self.stack.addWidget(ident)
        iv = QtWidgets.QVBoxLayout(ident); iv.setAlignment(QtCore.Qt.AlignCenter)
        self.idn = QtWidgets.QLabel(ME); f = self.idn.font(); f.setPointSize(110); f.setBold(True); self.idn.setFont(f)
        self.idn.setStyleSheet("color:white;"); self.idn.setAlignment(QtCore.Qt.AlignCenter); iv.addWidget(self.idn)
        sub = QtWidgets.QLabel("This machine is part of your render farm"); sub.setStyleSheet("color:#dbeaff;font-size:22pt;"); sub.setAlignment(QtCore.Qt.AlignCenter); iv.addWidget(sub)
        self.tick_t = QtCore.QTimer(self); self.tick_t.timeout.connect(self.tick); self.tick_t.start(1000)
        self.guard_t = QtCore.QTimer(self); self.guard_t.timeout.connect(self.guard); self.guard_t.start(300)
        self.tick()

    def ask_unlock(self):
        if time.time() - self.t0 < 3: return          # ignore stray clicks/keys right after the lock appears
        if not has_pin(): return                       # without a PIN the button is press-and-hold (hold_done)
        self.releaseKeyboard(); self.asking = True      # the PIN box needs the keyboard
        try: text, ok = QtWidgets.QInputDialog.getText(self, "Unlock", "PIN:", QtWidgets.QLineEdit.Password)
        finally: self.asking = False
        if ok and pin_ok(text): self.quit_lock()
        elif ok: self.lbl["lock"].setText("Wrong PIN")

    def hold_done(self):
        if not has_pin(): self.quit_lock("held unlock button")

    def quit_lock(self, why="unlock"):
        print(f"lock closing: {why} after {time.time() - self.t0:.0f}s", flush=True)
        try: os.remove(FLAG)
        except OSError: pass
        self.allow_close = True
        try: self.releaseKeyboard(); self.releaseMouse()
        except Exception: pass
        for c in self.covers: c.hide()
        QtWidgets.QApplication.quit()

    def tick(self):
        if not os.path.exists(FLAG) or time.time() - self.t0 > MAX_HOURS * 3600:   # unlocked remotely / expired
            return self.quit_lock('flag removed' if not os.path.exists(FLAG) else 'expired')
        try:                                                    # dashboard buttons arrive here while locked
            c = json.load(open(CMD)); os.remove(CMD)
            if time.time() - c.get("ts", 0) < 60:
                if c.get("mode") == "identify": self.flash_until = time.time() + 5
                elif c.get("mode") in ("live", "stop"): self.flash_until = 0
        except Exception: pass
        self.stack.setCurrentIndex(1 if time.time() < self.flash_until else 0)
        self.btn.setVisible(True); self.btn.setText("Unlock" if has_pin() else "Hold to unlock"); self.hint.setVisible(not has_pin())
        self.guard()
        self.lbl["lock"].setText("LOCKED  -  this machine is rendering for you" if self.lbl["lock"].text() != "Wrong PIN" else "Wrong PIN")
        self.lbl["name"].setText(ME)
        s = read_state()
        if not s: self.lbl["state"].setText("Waiting for farm data…"); return
        w = s["workers"].get(ME, {}); rend = w.get("rendering") or []
        self.lbl["state"].setText(f"{w.get('state', 'Offline')}   ·   load {w.get('load', '?')}")
        if rend:
            r = rend[0]; self.lbl["job"].setText(r["job"]); self.lbl["frames"].setText(f"Rendering {r['frames']}   {r.get('progress', '')}")
        else: self.lbl["job"].setText("Idle"); self.lbl["frames"].setText("Waiting for work")
        j = next((j for j in reversed(s["jobs"]) if rend and j["name"] == rend[0]["job"]), (s["jobs"][-1] if s["jobs"] else None))
        if j and j["total"]:
            self.bar.setMaximum(j["total"]); self.bar.setValue(j["done"]); self.lbl["pct"].setText(f"{j['name']}: {j['done']}/{j['total']} tasks")
        else: self.bar.setValue(0); self.lbl["pct"].setText("")
        tot = sum(v["done"] for v in s["split"].values()) or 0
        names = sorted(set(list(s["workers"].keys()) + list(s["split"].keys())))
        self.split.parts = [((s["split"].get(n, {}).get("done", 0) / tot) if tot else 0, COLORS[i % len(COLORS)]) for i, n in enumerate(names)]
        self.split.update()
        self.legend.setText("\n".join(f"● {n}{'  (this machine)' if n == ME else ''}: {s['split'].get(n, {}).get('done', 0)} tasks" for n in names))

    def guard(self):
        """Every 0.3 s: cover every monitor, stay on top and focused, keep the keyboard grabbed (X11)."""
        scr = QtWidgets.QApplication.screens(); prim = QtWidgets.QApplication.primaryScreen()
        if self.windowHandle() and self.windowHandle().screen() is not prim and prim: self.windowHandle().setScreen(prim)
        if self.geometry() != prim.geometry(): self.setGeometry(prim.geometry())
        others = [x for x in scr if x is not prim]
        while len(self.covers) < len(others):
            c = QtWidgets.QWidget(None, wflags()); c.setStyleSheet(f"background:{BG};")
            lab = QtWidgets.QLabel(f"LOCKED  -  {ME}", c); lab.setStyleSheet(f"color:{DIM};font-size:28pt;"); lab.setAlignment(QtCore.Qt.AlignCenter)
            QtWidgets.QVBoxLayout(c).addWidget(lab); self.covers.append(c)
        for c, x in zip(self.covers, others):
            c.setGeometry(x.geometry()); c.show(); c.raise_()
        for c in self.covers[len(others):]: c.hide()
        if self.asking: return
        if not self.isVisible(): self.showFullScreen()
        self.raise_()
        if not self.isActiveWindow(): self.activateWindow()
        if QtWidgets.QApplication.platformName() == "xcb":
            try: self.grabKeyboard()
            except Exception: pass

    def closeEvent(self, e):             # Alt+F4 / window-manager close: a lock does not close
        if self.allow_close: e.accept()
        else: e.ignore()

    def keyPressEvent(self, e):          # no Esc-to-close: it is a lock
        e.ignore()


def main():
    app = QtWidgets.QApplication(sys.argv)
    # Houdini's Qt has no fontconfig: load real font files ourselves, otherwise every letter is drawn as an empty box
    fam = None
    for f in ("/usr/share/fonts/dejavu-sans-fonts/DejaVuSans.ttf", "/usr/share/fonts/dejavu-sans-fonts/DejaVuSans-Bold.ttf",
              "/usr/share/fonts/cantarell/Cantarell-Regular.otf", "/usr/share/fonts/cantarell/Cantarell-Bold.otf"):
        i = QtGui.QFontDatabase.addApplicationFont(f)
        if i >= 0 and fam is None: fam = QtGui.QFontDatabase.applicationFontFamilies(i)[0]
    if fam is None:                      # fall back to Houdini's own bundled font
        for f in os.popen("ls /opt/hfs*/houdini/fonts/SideFX-SourceSansPro-Regular.ttf 2>/dev/null").read().split():
            i = QtGui.QFontDatabase.addApplicationFont(f)
            if i >= 0: fam = QtGui.QFontDatabase.applicationFontFamilies(i)[0]; break
    if fam: app.setFont(QtGui.QFont(fam, 11)); global FONT; FONT = fam
    app.setQuitOnLastWindowClosed(False)
    w = Lock(); w.showFullScreen()
    if os.environ.get("FARM_LOCK_SELFTEST"):
        QtCore.QTimer.singleShot(1500, app.quit)
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
