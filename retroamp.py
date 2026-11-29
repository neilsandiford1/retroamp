"""RetroAmp - a tiny always-on-top classic-skin (.wsz) mini player for Spotify on Windows.

Reads/controls whatever Spotify is playing through the Windows media session (SMTC),
shows a spectrum analyser from WASAPI loopback capture, and controls Spotify's own
app volume through the Windows mixer.
"""
import asyncio
import ctypes
import datetime as dt
import glob
import io
import json
import os
import re
import sys
import threading
import time
import tkinter as tk
import zipfile
from tkinter import filedialog
import ctypes.wintypes as _wt


def _declare_win32():
    """64-bit safe signatures: without these ctypes passes handles as 32-bit ints, so e.g.
    HWND_TOPMOST (-1) arrives as an invalid handle and SetWindowPos silently fails."""
    u = ctypes.windll.user32
    H = _wt.HWND
    u.SetWindowPos.argtypes = [H, H, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_uint]
    u.SetWindowPos.restype = _wt.BOOL
    u.GetParent.argtypes = [H]
    u.GetParent.restype = H
    u.ShowWindow.argtypes = [H, ctypes.c_int]
    u.GetWindowLongW.argtypes = [H, ctypes.c_int]
    u.GetWindowLongW.restype = ctypes.c_long
    u.SetWindowLongW.argtypes = [H, ctypes.c_int, ctypes.c_long]
    u.SetWindowLongW.restype = ctypes.c_long
    u.FindWindowW.argtypes = [_wt.LPCWSTR, _wt.LPCWSTR]
    u.FindWindowW.restype = H
    u.FindWindowExW.argtypes = [H, H, _wt.LPCWSTR, _wt.LPCWSTR]
    u.FindWindowExW.restype = H
    u.GetWindowRect.argtypes = [H, ctypes.POINTER(_wt.RECT)]
    u.GetForegroundWindow.restype = H
    u.GetClassNameW.argtypes = [H, _wt.LPWSTR, ctypes.c_int]
    u.IsWindowVisible.argtypes = [H]


_declare_win32()
HWND_TOPMOST = _wt.HWND(-1)

import numpy as np
from PIL import Image, ImageTk

APP = "RetroAmp"
W, H = 275, 116
BASE_DIR = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
USER_SKINS = os.path.join(os.path.dirname(os.path.abspath(sys.argv[0])), "skins")
CFG_DIR = os.path.join(os.environ.get("APPDATA", "."), APP)
CFG_PATH = os.path.join(CFG_DIR, "config.json")


# ----------------------------------------------------------------------------- config
def load_cfg():
    cfg = {"skin": None, "x": 200, "y": 200, "scale": 1.5, "opacity": 1.0,
           "topmost": True, "remaining": False, "vis": 0,
           "taskbar": False, "strip_x": None}
    try:
        with open(CFG_PATH, "r", encoding="utf-8") as f:
            cfg.update(json.load(f))
    except Exception:
        pass
    return cfg


def save_cfg(cfg):
    try:
        os.makedirs(CFG_DIR, exist_ok=True)
        with open(CFG_PATH, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2)
    except Exception:
        pass


def skin_dirs():
    out = []
    for d in (USER_SKINS, os.path.join(BASE_DIR, "skins")):
        if os.path.isdir(d) and d not in out:
            out.append(d)
    return out


def list_skins():
    seen, out = set(), []
    for d in skin_dirs():
        for p in sorted(glob.glob(os.path.join(d, "*.wsz")) + glob.glob(os.path.join(d, "*.zip"))):
            if os.path.basename(p).lower() not in seen:
                seen.add(os.path.basename(p).lower())
                out.append(p)
    return out


# ----------------------------------------------------------------------------- skin
def decode_rle_bmp(data):
    """Tolerant RLE4/RLE8 BMP decoder - old skins often have truncated RLE data Pillow rejects."""
    import struct
    off = struct.unpack_from("<I", data, 10)[0]
    hsz, w, h, _, bpp, comp = struct.unpack_from("<IiiHHI", data, 14)
    clr = struct.unpack_from("<I", data, 46)[0] if hsz >= 40 else 0
    n = clr or (1 << bpp)
    pal = []
    for i in range(n):
        p = 14 + hsz + i * 4
        if p + 3 > len(data):
            break
        b, g, r = data[p], data[p + 1], data[p + 2]
        pal.append((r, g, b))
    bottom_up = h > 0
    h = abs(h)
    idx = np.zeros((h, w), dtype=np.uint8)
    x = y = 0
    i = off
    L = len(data)
    while i + 1 < L and y < h:
        c, v = data[i], data[i + 1]
        i += 2
        if c > 0:
            for k in range(c):
                if x < w:
                    idx[y, x] = v if comp == 1 else ((v >> 4) if k % 2 == 0 else (v & 15))
                x += 1
        elif v == 0:
            x, y = 0, y + 1
        elif v == 1:
            break
        elif v == 2:
            if i + 1 >= L:
                break
            x += data[i]
            y += data[i + 1]
            i += 2
        else:
            if comp == 1:
                run = data[i:i + v]
                for k, b in enumerate(run):
                    if x + k < w:
                        idx[y, x + k] = b
                x += v
                i += v + (v & 1)
            else:
                nb = (v + 1) // 2
                run = data[i:i + nb]
                for k in range(v):
                    if k // 2 < len(run) and x < w:
                        b = run[k // 2]
                        idx[y, x] = (b >> 4) if k % 2 == 0 else (b & 15)
                    x += 1
                i += nb + (nb & 1)
    palarr = np.array(pal + [(0, 0, 0)] * (256 - len(pal)), dtype=np.uint8)
    rgb = palarr[idx]
    if bottom_up:
        rgb = rgb[::-1]
    return Image.fromarray(np.ascontiguousarray(rgb), "RGB")


def open_bmp(data):
    try:
        im = Image.open(io.BytesIO(data))
        return im.convert("RGB")
    except Exception:
        return decode_rle_bmp(data)


class Skin:
    SHEETS = ["main", "titlebar", "cbuttons", "numbers", "nums_ex", "text", "playpaus",
              "posbar", "volume", "balance", "shufrep", "monoster", "pledit"]

    def __init__(self, path, fallback=None):
        self.path = path
        self.sheets = {}
        self.viscolors = None
        files = {}
        with zipfile.ZipFile(path) as z:
            for n in z.namelist():
                base = os.path.basename(n).lower()
                if base:
                    files[base] = n
            for s in self.SHEETS:
                key = s + ".bmp"
                if key in files:
                    try:
                        self.sheets[s] = open_bmp(z.read(files[key]))
                    except Exception:
                        pass
            if "viscolor.txt" in files:
                self.viscolors = self._parse_vis(z.read(files["viscolor.txt"]).decode("latin1"))
        # NUMS_EX is the extended digit sheet some skins use instead of NUMBERS
        if "numbers" not in self.sheets and "nums_ex" in self.sheets:
            self.sheets["numbers"] = self.sheets["nums_ex"]
        if fallback is not None:
            for k, v in fallback.sheets.items():
                self.sheets.setdefault(k, v)
            if not self.viscolors:
                self.viscolors = fallback.viscolors
        if not self.viscolors:
            self.viscolors = [(0, 0, 0), (24, 33, 41)] + [(0, 200, 0)] * 16 + [(255, 255, 255)] * 5 + [(150, 150, 150)]

    @staticmethod
    def _parse_vis(txt):
        cols = []
        for line in txt.splitlines():
            nums = re.findall(r"\d+", line.split("//")[0])
            if len(nums) >= 3:
                cols.append(tuple(min(255, int(n)) for n in nums[:3]))
        while len(cols) < 24:
            cols.append(cols[-1] if cols else (0, 0, 0))
        return cols[:24]

    def sprite(self, sheet, x, y, w, h):
        im = self.sheets.get(sheet)
        if im is None:
            return None
        return im.crop((x, y, x + w, y + h))


def logo_image(skin, size):
    """The skin's logo badge (bottom-right corner of the main window) as a transparent square icon."""
    sp = skin.sprite("main", 248, 87, 20, 20) if skin else None
    if sp is None:
        return None
    a = np.array(sp.convert("RGBA"))
    bg = a[0, 0, :3].astype(int)
    near_bg = np.abs(a[:, :, :3].astype(int) - bg).sum(axis=2) < 30
    a[near_bg, 3] = 0
    glyph = Image.fromarray(a, "RGBA")
    box = glyph.getbbox() or (0, 0, 20, 20)
    glyph = glyph.crop(box)
    k = size // max(glyph.size)
    if k >= 2:  # whole-pixel scaling keeps the pixel art crisp
        big = glyph.resize((glyph.width * k, glyph.height * k), Image.NEAREST)
    else:  # small icon sizes: smooth resample to fit
        f = size / max(glyph.size)
        big = glyph.resize((max(1, round(glyph.width * f)), max(1, round(glyph.height * f))), Image.LANCZOS)
    out = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    out.paste(big, ((size - big.width) // 2, (size - big.height) // 2))
    return out


# Character positions in TEXT.BMP (5x6 cells)
FONT = {}
for i, c in enumerate("abcdefghijklmnopqrstuvwxyz\"@"):
    FONT[c] = (i, 0)
FONT[" "] = (30, 0)
for i, c in enumerate("0123456789….:()-'!_+\\/[]^&%,=$#"):
    FONT[c] = (i, 1)
for i, c in enumerate("åöä?*"):
    FONT[c] = (i, 2)
ASCII_FALLBACK = {"<": "(", ">": ")", "{": "(", "}": ")", "|": "!", ";": ":", "~": "-", "`": "'",
                  "’": "'", "‘": "'", "“": "\"", "”": "\"", "–": "-", "—": "-",
                  "é": "e", "è": "e", "ê": "e", "á": "a", "à": "a", "í": "i",
                  "ó": "o", "ú": "u", "ü": "u", "ñ": "n", "ç": "c", "ø": "o"}

CONTROLS = {
    "option": (6, 3, 9, 9), "minimize": (244, 3, 9, 9), "shade": (254, 3, 9, 9), "close": (264, 3, 9, 9),
    "prev": (16, 88, 23, 18), "play": (39, 88, 23, 18), "pause": (62, 88, 23, 18),
    "stop": (85, 88, 23, 18), "next": (108, 88, 22, 18), "eject": (136, 89, 22, 16),
    "shuffle": (164, 89, 47, 15), "repeat": (210, 89, 28, 15),
    "eq": (219, 58, 23, 12), "pl": (242, 58, 23, 12),
    "posbar": (16, 72, 248, 10), "volume": (107, 57, 68, 13), "balance": (177, 57, 38, 13),
    "time": (36, 26, 63, 13), "vis": (24, 43, 76, 16),
}


# ----------------------------------------------------------------------------- media session (SMTC)
class Media:
    """Polls the Windows media session in a background asyncio loop."""

    def __init__(self):
        self.lock = threading.Lock()
        self.info = {"app": None, "artist": "", "title": "", "status": 0, "pos": 0.0, "dur": 0.0,
                     "stamp": time.time(), "shuffle": False, "repeat": 0}
        self.loop = asyncio.new_event_loop()
        self.session = None
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        asyncio.set_event_loop(self.loop)
        self.loop.run_until_complete(self._poll())

    async def _poll(self):
        from winrt.windows.media.control import GlobalSystemMediaTransportControlsSessionManager as Mgr
        mgr = None
        while True:
            try:
                if mgr is None:
                    mgr = await Mgr.request_async()
                sess = None
                for s in mgr.get_sessions():
                    if "spotify" in (s.source_app_user_model_id or "").lower():
                        sess = s
                        break
                if sess is None:
                    sess = mgr.get_current_session()
                self.session = sess
                if sess is None:
                    with self.lock:
                        self.info.update(app=None, status=0)
                else:
                    props = await sess.try_get_media_properties_async()
                    pb = sess.get_playback_info()
                    tl = sess.get_timeline_properties()
                    pos = tl.position.total_seconds()
                    dur = (tl.end_time - tl.start_time).total_seconds()
                    status = int(pb.playback_status)
                    if status == 4:  # playing: extrapolate from when the timeline was last updated
                        try:
                            age = (dt.datetime.now(dt.timezone.utc) - tl.last_updated_time).total_seconds()
                            if 0 < age < 24 * 3600:
                                pos += age
                        except Exception:
                            pass
                    with self.lock:
                        same = (self.info["title"] == props.title and self.info["artist"] == props.artist)
                        # keep our own smooth clock unless the session reports a real jump
                        cur = self._position_locked()
                        if not (same and status == self.info["status"] and abs(cur - pos) < 2.5):
                            self.info["pos"], self.info["stamp"] = pos, time.time()
                        self.info.update(app=sess.source_app_user_model_id, artist=props.artist or "",
                                         title=props.title or "", status=status, dur=max(0.0, dur),
                                         shuffle=bool(pb.is_shuffle_active),
                                         repeat=int(pb.auto_repeat_mode) if pb.auto_repeat_mode is not None else 0)
            except Exception:
                mgr = None
                await asyncio.sleep(2)
            await asyncio.sleep(0.5)

    def _position_locked(self):
        i = self.info
        p = i["pos"] + (time.time() - i["stamp"] if i["status"] == 4 else 0)
        return min(p, i["dur"]) if i["dur"] > 0 else p

    def snapshot(self):
        with self.lock:
            d = dict(self.info)
            d["pos"] = self._position_locked()
        return d

    def command(self, name, arg=None):
        async def go():
            s = self.session
            if s is None:
                return
            try:
                if name == "play":
                    await s.try_play_async()
                elif name == "pause":
                    await s.try_pause_async()
                elif name == "toggle":
                    await s.try_toggle_play_pause_async()
                elif name == "stop":
                    ok = await s.try_stop_async()
                    if not ok:
                        await s.try_pause_async()
                    await s.try_change_playback_position_async(0)
                elif name == "next":
                    await s.try_skip_next_async()
                elif name == "prev":
                    await s.try_skip_previous_async()
                elif name == "seek":
                    await s.try_change_playback_position_async(int(arg * 10_000_000))
                    with self.lock:
                        self.info["pos"], self.info["stamp"] = arg, time.time()
                elif name == "shuffle":
                    await s.try_change_shuffle_active_async(bool(arg))
                elif name == "repeat":
                    from winrt.windows.media import MediaPlaybackAutoRepeatMode as R
                    await s.try_change_auto_repeat_mode_async(R(arg))
            except Exception:
                pass
        asyncio.run_coroutine_threadsafe(go(), self.loop)


# ----------------------------------------------------------------------------- audio (loopback analyser)
class Analyser:
    BANDS = 19

    def __init__(self):
        self.lock = threading.Lock()
        self.buf = np.zeros(2048, dtype=np.float32)
        self.last = 0.0
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        try:
            import pyaudiowpatch as pyaudio
        except Exception:
            return
        while True:
            p = stream = None
            try:
                p = pyaudio.PyAudio()
                wasapi = p.get_host_api_info_by_type(pyaudio.paWASAPI)
                spk = p.get_device_info_by_index(wasapi["defaultOutputDevice"])
                if not spk.get("isLoopbackDevice"):
                    for lb in p.get_loopback_device_info_generator():
                        if spk["name"] in lb["name"]:
                            spk = lb
                            break
                ch = max(1, int(spk["maxInputChannels"]))
                rate = int(spk["defaultSampleRate"])
                self.rate = rate
                default_name = spk["name"]

                def cb(data, frames, tinfo, status):
                    a = np.frombuffer(data, dtype=np.int16).astype(np.float32) / 32768.0
                    if ch > 1:
                        a = a.reshape(-1, ch).mean(axis=1)
                    with self.lock:
                        n = len(a)
                        if n >= len(self.buf):
                            self.buf[:] = a[-len(self.buf):]
                        else:
                            self.buf = np.roll(self.buf, -n)
                            self.buf[-n:] = a
                        self.last = time.time()
                    return (None, pyaudio.paContinue)

                stream = p.open(format=pyaudio.paInt16, channels=ch, rate=rate, input=True,
                                frames_per_buffer=512, input_device_index=spk["index"], stream_callback=cb)
                # re-open if the default output device changes
                while stream.is_active():
                    time.sleep(2)
                    try:
                        w = p.get_host_api_info_by_type(pyaudio.paWASAPI)
                        cur = p.get_device_info_by_index(w["defaultOutputDevice"])["name"]
                        if cur not in default_name:
                            break
                    except Exception:
                        break
            except Exception:
                time.sleep(3)
            finally:
                try:
                    if stream:
                        stream.close()
                    if p:
                        p.terminate()
                except Exception:
                    pass

    def get(self):
        with self.lock:
            if time.time() - self.last > 0.25:  # loopback delivers nothing during silence
                return None
            return self.buf.copy()


# ----------------------------------------------------------------------------- Spotify app volume
class AppVolume:
    def __init__(self):
        self.vol = None
        self.iface = None
        self.next_try = 0

    def _find(self):
        try:
            from pycaw.pycaw import AudioUtilities
            for s in AudioUtilities.GetAllSessions():
                if s.Process and s.Process.name().lower() == "spotify.exe":
                    return s.SimpleAudioVolume
        except Exception:
            pass
        return None

    def get(self):
        if self.iface is None and time.time() > self.next_try:
            self.iface = self._find()
            self.next_try = time.time() + 3
        if self.iface is not None:
            try:
                self.vol = float(self.iface.GetMasterVolume())
            except Exception:
                self.iface = None
        return self.vol

    def set(self, v):
        v = max(0.0, min(1.0, v))
        self.vol = v
        if self.iface is None:
            self.iface = self._find()
        if self.iface is not None:
            try:
                self.iface.SetMasterVolume(v, None)
            except Exception:
                self.iface = None


# ----------------------------------------------------------------------------- the player window
class Player:
    def __init__(self):
        self.cfg = load_cfg()
        skins = list_skins()
        if not skins:
            skins = self._ask_for_first_skin()
        # the first skin found doubles as the fallback for any sheets another skin is missing
        preferred = [p for p in skins if os.path.basename(p).lower().startswith("base")] or skins
        self.base = None
        for p in preferred:
            try:
                self.base = Skin(p)
                break
            except Exception:
                continue
        self.skin = self._load_skin(self.cfg.get("skin")) or self.base
        if self.skin is None:
            raise SystemExit("No usable skin found - put a classic .wsz skin in the skins folder.")

        self.media = Media()
        self.audio = Analyser()
        self.appvol = AppVolume()

        self.pressed = None      # control name held down
        self.hover_in = False    # pointer still inside the pressed control
        self.drag = None         # window drag offset
        self.seek_drag = None    # seconds while dragging the position bar
        self.vol_drag = False
        self.bars = np.zeros(Analyser.BANDS)
        self.peaks = np.zeros(Analyser.BANDS)
        self.peak_hold = np.zeros(Analyser.BANDS)
        self.marquee_text = None
        self.marquee_img = None
        self.marquee_off = 0
        self.marquee_tick = 0
        self.eq_on = False
        self.pl_on = False

        self.root = tk.Tk()
        self.root.title(APP)
        self.root.overrideredirect(True)
        self.root.configure(bg="black")
        self.label = tk.Label(self.root, bd=0, highlightthickness=0, bg="black")
        self.label.pack()
        self.photo = None
        self.set_icon()
        self._apply_window()
        self.root.geometry(f"+{int(self.cfg['x'])}+{int(self.cfg['y'])}")

        self.label.bind("<ButtonPress-1>", self.on_down)
        self.label.bind("<B1-Motion>", self.on_move)
        self.label.bind("<ButtonRelease-1>", self.on_up)
        self.label.bind("<Double-Button-1>", self.on_double)
        self.label.bind("<Button-3>", self.on_menu)
        self.label.bind("<MouseWheel>", self.on_wheel)
        self.root.bind("<space>", lambda e: self.media.command("toggle"))
        self.root.bind("<Left>", lambda e: self.media.command("prev"))
        self.root.bind("<Right>", lambda e: self.media.command("next"))
        self.root.bind("<Up>", lambda e: self._nudge_volume(0.05))
        self.root.bind("<Down>", lambda e: self._nudge_volume(-0.05))
        self.samples = None
        self.build_strip()
        self.root.after(50, self._show_in_taskbar)
        if self.cfg.get("taskbar"):
            self.root.after(300, lambda: self.set_taskbar_mode(True))
        self.keep_on_taskbar()
        self.tick()

    @staticmethod
    def _ask_for_first_skin():
        """No skins bundled: ask for a classic .wsz skin and copy it into the skins folder."""
        import shutil
        from tkinter import messagebox
        r = tk.Tk()
        r.withdraw()
        messagebox.showinfo(APP, "RetroAmp needs a classic (Winamp 2.x style) .wsz skin.\n\n"
                                 "Choose one now - it will be copied into the skins folder.")
        p = filedialog.askopenfilename(title="Choose a classic skin",
                                       filetypes=[("Classic skins", "*.wsz *.zip"), ("All files", "*.*")])
        r.destroy()
        if not p:
            raise SystemExit(0)
        os.makedirs(USER_SKINS, exist_ok=True)
        dest = os.path.join(USER_SKINS, os.path.basename(p))
        if os.path.abspath(p) != os.path.abspath(dest):
            shutil.copy2(p, dest)
        return [dest]

    # ---- window helpers
    def _load_skin(self, path):
        if not path or not os.path.exists(path):
            return None
        try:
            return Skin(path, fallback=self.base)
        except Exception:
            return None

    def set_icon(self):
        try:
            imgs = [logo_image(self.skin, n) for n in (256, 48, 32, 16)]
            self._icon_photos = [ImageTk.PhotoImage(i) for i in imgs if i is not None]
            if self._icon_photos:
                self.root.iconphoto(True, *self._icon_photos)
        except Exception:
            pass

    def _apply_window(self):
        s = float(self.cfg["scale"])
        self.root.geometry(f"{round(W * s)}x{round(H * s)}")
        self.root.attributes("-topmost", bool(self.cfg["topmost"]))
        self.root.attributes("-alpha", float(self.cfg["opacity"]))

    def _hwnd(self):
        return ctypes.windll.user32.GetParent(self.root.winfo_id())

    def _show_in_taskbar(self, tries=8):
        """Give the borderless main window a taskbar button (retries until the window is really up)."""
        if self.cfg.get("taskbar"):
            return
        try:
            u = ctypes.windll.user32
            GWL_EXSTYLE, WS_EX_APPWINDOW, WS_EX_TOOLWINDOW = -20, 0x40000, 0x80
            hwnd = self._hwnd()
            style = u.GetWindowLongW(hwnd, GWL_EXSTYLE)
            ok = (style & WS_EX_APPWINDOW) and not (style & WS_EX_TOOLWINDOW) and u.IsWindowVisible(hwnd)
            if not ok and hwnd:
                u.SetWindowLongW(hwnd, GWL_EXSTYLE, (style & ~WS_EX_TOOLWINDOW) | WS_EX_APPWINDOW)
                u.ShowWindow(hwnd, 0)  # SW_HIDE: the taskbar only notices the style change on re-show
                u.ShowWindow(hwnd, 8)  # SW_SHOWNA
            if tries > 0:
                self.root.after(400, lambda: self._show_in_taskbar(tries - 1))
        except Exception:
            pass

    def minimize(self):
        try:
            ctypes.windll.user32.ShowWindow(self._hwnd(), 6)  # SW_MINIMIZE
        except Exception:
            pass

    def quit(self):
        self.cfg["x"], self.cfg["y"] = self.root.winfo_x(), self.root.winfo_y()
        save_cfg(self.cfg)
        self.root.destroy()
        os._exit(0)

    # ---- input
    def _pt(self, e):
        s = float(self.cfg["scale"])
        return e.x / s, e.y / s

    def _hit(self, x, y):
        for name, (cx, cy, cw, ch) in CONTROLS.items():
            if cx <= x < cx + cw and cy <= y < cy + ch:
                return name
        return None

    def on_down(self, e):
        x, y = self._pt(e)
        name = self._hit(x, y)
        info = self.media.snapshot()
        if name == "posbar":
            if info["dur"] > 0:
                self.pressed = name
                self.seek_drag = self._posbar_seconds(x, info["dur"])
            return
        if name == "volume":
            self.pressed = name
            self.vol_drag = True
            self._volume_from_x(x)
            return
        if name in ("vis", "time", None, "balance"):
            if name == "vis":
                self.cfg["vis"] = (int(self.cfg.get("vis", 0)) + 1) % 3
            elif name == "time":
                self.cfg["remaining"] = not self.cfg["remaining"]
            self.drag = (e.x_root - self.root.winfo_x(), e.y_root - self.root.winfo_y())
            return
        self.pressed, self.hover_in = name, True

    def on_move(self, e):
        x, y = self._pt(e)
        if self.drag:
            self.root.geometry(f"+{e.x_root - self.drag[0]}+{e.y_root - self.drag[1]}")
        elif self.pressed == "posbar":
            self.seek_drag = self._posbar_seconds(x, self.media.snapshot()["dur"])
        elif self.pressed == "volume":
            self._volume_from_x(x)
        elif self.pressed:
            self.hover_in = self._hit(x, y) == self.pressed

    def on_up(self, e):
        name, inside = self.pressed, self.hover_in
        self.pressed, self.hover_in = None, False
        if self.drag:
            self.drag = None
            self.cfg["x"], self.cfg["y"] = self.root.winfo_x(), self.root.winfo_y()
            save_cfg(self.cfg)
            return
        if name == "posbar":
            if self.seek_drag is not None:
                self.media.command("seek", self.seek_drag)
            self.seek_drag = None
            return
        if name == "volume":
            self.vol_drag = False
            return
        if not inside or not name:
            return
        info = self.media.snapshot()
        m = self.media.command
        if name == "play":
            m("play")
        elif name == "pause":
            m("toggle")
        elif name in ("stop", "next", "prev"):
            m(name)
        elif name == "shuffle":
            m("shuffle", not info["shuffle"])
        elif name == "repeat":
            m("repeat", {0: 2, 2: 1, 1: 0}.get(info["repeat"], 0))  # off -> all -> one -> off
        elif name == "eject":
            self.open_spotify()
        elif name == "close":
            self.quit()
        elif name == "minimize":
            self.minimize()
        elif name == "shade":
            self.set_taskbar_mode(True)
        elif name == "option":
            self.on_menu(e)
        elif name == "eq":
            self.eq_on = not self.eq_on
        elif name == "pl":
            self.pl_on = not self.pl_on

    def on_double(self, e):
        x, y = self._pt(e)
        if y < 14 and self._hit(x, y) is None:  # double-click title bar: toggle double size
            self.set_scale(1 if float(self.cfg["scale"]) > 1 else 1.5)

    def on_wheel(self, e):
        self._nudge_volume(0.03 if e.delta > 0 else -0.03)

    def _nudge_volume(self, d):
        v = self.appvol.get()
        if v is not None:
            self.appvol.set(v + d)

    def _posbar_seconds(self, x, dur):
        frac = (x - 16 - 14.5) / (248 - 29)
        return max(0.0, min(1.0, frac)) * dur

    def _volume_from_x(self, x):
        self.appvol.set((x - 107 - 7) / (68 - 14))

    def open_spotify(self):
        try:
            os.startfile("spotify:")
        except Exception:
            pass

    # ---- menu
    def on_menu(self, e):
        m = tk.Menu(self.root, tearoff=0)
        skins = tk.Menu(m, tearoff=0)
        for p in list_skins():
            cur = os.path.abspath(p) == os.path.abspath(self.skin.path)
            skins.add_command(label=os.path.splitext(os.path.basename(p))[0] + ("  ✓" if cur else ""),
                              command=lambda p=p: self.set_skin(p))
        skins.add_separator()
        skins.add_command(label="Load skin...", command=self.pick_skin)
        skins.add_command(label="Open skins folder", command=self.open_skins_folder)
        m.add_cascade(label="Skins", menu=skins)
        size = tk.Menu(m, tearoff=0)
        for s in (0.75, 1, 1.25, 1.5, 2, 3):
            size.add_command(label=f"{s:g}x" + ("  ✓" if abs(s - float(self.cfg["scale"])) < 0.01 else ""),
                             command=lambda s=s: self.set_scale(s))
        m.add_cascade(label="Size", menu=size)
        op = tk.Menu(m, tearoff=0)
        for o in (1.0, 0.9, 0.75, 0.5):
            op.add_command(label=f"{int(o * 100)}%" + ("  ✓" if abs(o - self.cfg["opacity"]) < 0.01 else ""),
                           command=lambda o=o: self.set_opacity(o))
        m.add_cascade(label="Opacity", menu=op)
        vis = tk.Menu(m, tearoff=0)
        for i, lbl in enumerate(("Spectrum analyser", "Oscilloscope", "Off")):
            vis.add_command(label=lbl + ("  ✓" if i == int(self.cfg.get("vis", 0)) else ""),
                            command=lambda i=i: self.cfg.update(vis=i))
        m.add_cascade(label="Visualisation", menu=vis)
        tbm = bool(self.cfg.get("taskbar"))
        m.add_command(label="Taskbar mode" + ("  ✓" if tbm else ""), command=lambda: self.set_taskbar_mode(not tbm))
        sw = tk.Menu(m, tearoff=0)
        cur = self.cfg.get("strip_width", "compact")
        for key, lbl in (("full", "Full"), ("compact", "Compact (no logo)"), ("mini", "Mini (no logo or visualiser)")):
            sw.add_command(label=lbl + ("  ✓" if key == cur else ""), command=lambda k=key: self.set_strip_width(k))
        m.add_cascade(label="Taskbar strip width", menu=sw)
        sm = bool(self.cfg.get("smooth", True))
        tsz = tk.Menu(m, tearoff=0)
        cur_t = float(self.cfg.get("strip_text", 0.75))
        for v, lbl in ((1.0, "Large"), (0.75, "Medium"), (0.5, "Small")):
            tsz.add_command(label=lbl + ("  \u2713" if abs(v - cur_t) < 0.01 else ""),
                            command=lambda v=v: self.cfg.update(strip_text=v) or save_cfg(self.cfg))
        m.add_cascade(label="Taskbar strip text size", menu=tsz)
        sf = bool(self.cfg.get("skin_font", True))
        m.add_command(label="Skin pixel font on strip" + ("  ✓" if sf else ""),
                      command=lambda: self.cfg.update(skin_font=not sf) or save_cfg(self.cfg))
        m.add_command(label="Smooth taskbar strip" + ("  \u2713" if sm else ""),
                      command=lambda: self.cfg.update(smooth=not sm) or save_cfg(self.cfg))
        m.add_command(label="Always on top" + ("  ✓" if self.cfg["topmost"] else ""), command=self.toggle_top)
        m.add_separator()
        m.add_command(label="Open Spotify", command=self.open_spotify)
        m.add_command(label="Exit", command=self.quit)
        m.tk_popup(e.x_root, e.y_root)

    def set_skin(self, path):
        sk = self._load_skin(path)
        if sk:
            self.skin = sk
            self.cfg["skin"] = path
            self.marquee_text = None
            self.set_icon()
            save_cfg(self.cfg)

    def pick_skin(self):
        p = filedialog.askopenfilename(title="Choose a classic skin",
                                       filetypes=[("Classic skins", "*.wsz *.zip"), ("All files", "*.*")])
        if p:
            self.set_skin(p)

    def open_skins_folder(self):
        os.makedirs(USER_SKINS, exist_ok=True)
        os.startfile(USER_SKINS)

    def set_scale(self, s):
        self.cfg["scale"] = s
        self._apply_window()
        save_cfg(self.cfg)

    def set_opacity(self, o):
        self.cfg["opacity"] = o
        self._apply_window()
        save_cfg(self.cfg)

    def toggle_top(self):
        self.cfg["topmost"] = not self.cfg["topmost"]
        self._apply_window()
        save_cfg(self.cfg)

    # ---- drawing
    def paste(self, img, sheet, sx, sy, w, h, dx, dy):
        sp = self.skin.sprite(sheet, sx, sy, w, h)
        if sp is not None:
            img.paste(sp, (dx, dy))

    def text_image(self, s):
        sheet = self.skin.sheets.get("text")
        img = Image.new("RGB", (max(1, len(s) * 5), 6))
        if sheet is None:
            return img
        for i, ch in enumerate(s):
            c = ch.lower()
            c = ASCII_FALLBACK.get(c, c)
            col, row = FONT.get(c, FONT[" "])
            img.paste(sheet.crop((col * 5, row * 6, col * 5 + 5, row * 6 + 6)), (i * 5, 0))
        return img

    def draw_text(self, img, s, x, y):
        img.paste(self.text_image(s), (x, y))

    def btn(self, img, name, sheet, sx, sy, w, h, psx, psy):
        x, y, _, _ = CONTROLS[name]
        if self.pressed == name and self.hover_in:
            self.paste(img, sheet, psx, psy, w, h, x, y)
        else:
            self.paste(img, sheet, sx, sy, w, h, x, y)

    def render(self):
        sk = self.skin
        info = self.media.snapshot()
        playing = info["status"] == 4
        img = sk.sheets["main"].copy() if "main" in sk.sheets else Image.new("RGB", (W, H))

        # title bar + clutter bar
        self.paste(img, "titlebar", 27, 0, 275, 14, 0, 0)
        self.paste(img, "titlebar", 304, 0, 8, 43, 10, 22)
        self.btn(img, "option", "titlebar", 0, 0, 9, 9, 0, 9)
        self.btn(img, "minimize", "titlebar", 9, 0, 9, 9, 9, 9)
        self.btn(img, "shade", "titlebar", 0, 18, 9, 9, 9, 18)
        self.btn(img, "close", "titlebar", 18, 0, 9, 9, 18, 9)

        # play state indicator
        state_x = 0 if playing else (9 if info["status"] == 5 else 18)
        self.paste(img, "playpaus", state_x, 0, 9, 9, 26, 28)
        if info["app"]:
            self.paste(img, "playpaus", 39 if playing else 36, 0, 3, 9, 24, 28)

        # time
        if info["app"] and info["status"] in (4, 5):
            t = info["pos"] if self.seek_drag is None else self.seek_drag
            neg = bool(self.cfg["remaining"]) and info["dur"] > 0
            if neg:
                t = max(0.0, info["dur"] - t)
            t = int(t)
            mins, secs = min(99, t // 60), t % 60
            blink_off = info["status"] == 5 and int(time.time() * 2) % 2 == 0
            if not blink_off:
                if neg:
                    self.paste(img, "numbers", 20, 6, 5, 1, 38, 32)
                for d, x in ((mins // 10, 48), (mins % 10, 60), (secs // 10, 78), (secs % 10, 90)):
                    self.paste(img, "numbers", d * 9, 0, 9, 13, x, 26)

        # visualisation
        self.draw_vis(img)

        # marquee
        if info["app"]:
            name = " - ".join(p for p in (info["artist"], info["title"]) if p) or "Spotify"
            d = int(info["dur"])
            txt = f"{name} ({d // 60}:{d % 60:02d})" if d > 0 else name
        else:
            txt = "RetroAmp - waiting for Spotify..."
        if self.seek_drag is not None and info["dur"] > 0:
            s = int(self.seek_drag)
            txt_show = f"seek to: {s // 60}:{s % 60:02d}/{d // 60}:{d % 60:02d} ({int(100 * self.seek_drag / info['dur'])}%)"
            self.draw_text(img, txt_show[:31].ljust(31), 111, 27)
        elif self.vol_drag and self.appvol.vol is not None:
            self.draw_text(img, f"volume: {int(round(self.appvol.vol * 100))}%".ljust(31), 111, 27)
        else:
            self.draw_marquee(img, txt)

        # kbps / khz / stereo
        if info["app"] and info["status"] in (4, 5):
            self.draw_text(img, "320", 111, 43)
            self.draw_text(img, "44", 156, 43)
        self.paste(img, "monoster", 0, 0 if (playing and info["app"]) else 12, 29, 12, 239, 41)
        self.paste(img, "monoster", 29, 12, 27, 12, 212, 41)

        # volume
        vol = self.appvol.get()
        v = 0.75 if vol is None else vol
        frame = int(round(v * 27))
        self.paste(img, "volume", 0, frame * 15, 68, 13, 107, 57)
        tx = 107 + int(round(v * (68 - 14)))
        thumb = (0, 422) if self.pressed == "volume" else (15, 422)
        self.paste(img, "volume", thumb[0], thumb[1], 14, 11, tx, 58)
        # balance (centred, decorative)
        self.paste(img, "balance", 9, 0, 38, 13, 177, 57)
        self.paste(img, "balance", 15, 422, 14, 11, 177 + 12, 58)

        # eq / playlist buttons
        self.paste(img, "shufrep", 0, 73 if self.eq_on else 61, 23, 12, 219, 58)
        self.paste(img, "shufrep", 23, 73 if self.pl_on else 61, 23, 12, 242, 58)

        # position bar
        self.paste(img, "posbar", 0, 0, 248, 10, 16, 72)
        if info["app"] and info["dur"] > 0:
            t = info["pos"] if self.seek_drag is None else self.seek_drag
            frac = max(0.0, min(1.0, t / info["dur"]))
            px = 16 + int(round(frac * (248 - 29)))
            self.paste(img, "posbar", 278 if self.pressed == "posbar" else 248, 0, 29, 10, px, 72)

        # transport buttons
        self.btn(img, "prev", "cbuttons", 0, 0, 23, 18, 0, 18)
        self.btn(img, "play", "cbuttons", 23, 0, 23, 18, 23, 18)
        self.btn(img, "pause", "cbuttons", 46, 0, 23, 18, 46, 18)
        self.btn(img, "stop", "cbuttons", 69, 0, 23, 18, 69, 18)
        self.btn(img, "next", "cbuttons", 92, 0, 22, 18, 92, 18)
        self.btn(img, "eject", "cbuttons", 114, 0, 22, 16, 114, 16)

        # shuffle / repeat
        p_sh = self.pressed == "shuffle" and self.hover_in
        p_re = self.pressed == "repeat" and self.hover_in
        sy = (30 if info["shuffle"] else 0) + (15 if p_sh else 0)
        ry = (30 if info["repeat"] else 0) + (15 if p_re else 0)
        self.paste(img, "shufrep", 28, sy, 47, 15, 164, 89)
        self.paste(img, "shufrep", 0, ry, 28, 15, 210, 89)
        return img

    def draw_marquee(self, img, txt):
        full = txt + "  ***  "
        if full != self.marquee_text:
            self.marquee_text = full
            self.marquee_img = self.text_image(full)
            self.marquee_off = 0
        width = 154
        if len(txt) * 5 <= width:
            self.draw_text(img, txt.ljust(31)[:31], 111, 27)
            return
        mi = self.marquee_img
        if self.marquee_tick % 4 == 0:
            self.marquee_off = (self.marquee_off + 5) % mi.width
        strip = Image.new("RGB", (mi.width * 2, 6))
        strip.paste(mi, (0, 0))
        strip.paste(mi, (mi.width, 0))
        img.paste(strip.crop((self.marquee_off, 0, self.marquee_off + width, 6)), (111, 27))

    # ---- spectrum maths (shared by the main window and the taskbar strip)
    def update_bars(self, samples):
        vh = 16
        target = np.zeros(Analyser.BANDS)
        if samples is not None:
            n = len(samples)
            win = np.hanning(n)
            spec = np.abs(np.fft.rfft(samples * win)) * 2 / win.sum()
            rate = getattr(self.audio, "rate", 48000)
            freqs = np.fft.rfftfreq(n, 1 / rate)
            edges = np.geomspace(40, 16000, Analyser.BANDS + 1)
            for i in range(Analyser.BANDS):
                sel = spec[(freqs >= edges[i]) & (freqs < edges[i + 1])]
                mag = sel.max() if sel.size else 0.0
                db = 20 * np.log10(mag + 1e-9)
                db += 6 * i / (Analyser.BANDS - 1)  # slight treble boost
                target[i] = np.clip((db + 58) / 44 * vh, 0, vh)
        self.bars = np.where(target > self.bars, target, np.maximum(0, self.bars - 1.2))
        for i in range(Analyser.BANDS):
            if self.bars[i] >= self.peaks[i]:
                self.peaks[i], self.peak_hold[i] = self.bars[i], 8
            elif self.peak_hold[i] > 0:
                self.peak_hold[i] -= 1
            else:
                self.peaks[i] = max(0, self.peaks[i] - 0.5)

    def draw_vis(self, img):
        cols = self.skin.viscolors
        vw, vh = 76, 16
        a = np.zeros((vh, vw, 3), dtype=np.uint8)
        a[:, :] = cols[0]
        a[1::2, 1::2] = cols[1]
        mode = int(self.cfg.get("vis", 0))
        if mode == 0:
            for i in range(Analyser.BANDS):
                h = int(round(self.bars[i]))
                x = i * 4
                for r in range(vh - h, vh):
                    a[r, x:x + 3] = cols[2 + r]
                pk = int(round(self.peaks[i]))
                if pk > 0:
                    a[max(0, vh - pk), x:x + 3] = cols[23]
        elif mode == 1 and self.samples is not None:
            seg = self.samples[-vw * 8:].reshape(vw, 8).mean(axis=1)
            ys = np.clip((vh / 2 - seg * vh * 1.6).astype(int), 0, vh - 1)
            for x in range(vw):
                y = ys[x]
                a[y, x] = cols[18 + min(4, abs(y - vh // 2) // 2)]
        img.paste(Image.fromarray(a, "RGB"), (24, 43))

    # ---- taskbar strip (main windowshade bar + playlist windowshade bar)
    def build_strip(self):
        self.strip = tk.Toplevel(self.root)
        self.strip.overrideredirect(True)
        self.strip.configure(bg="black")
        self.strip.attributes("-topmost", True)
        self.strip_label = tk.Label(self.strip, bd=0, highlightthickness=0, bg="black")
        self.strip_label.pack()
        self.strip_photo = None
        self.strip_scale = 1.5
        self.strip_marquee_off = 0
        self.strip_hidden = False
        self.strip.withdraw()
        b = self.strip_label.bind
        b("<ButtonPress-1>", self.strip_down)
        b("<B1-Motion>", self.strip_move)
        b("<ButtonRelease-1>", self.strip_up)
        b("<Double-Button-1>", self.strip_double)
        b("<Button-3>", self.on_menu)
        b("<MouseWheel>", self.on_wheel)

    @staticmethod
    def _rect(hwnd):
        import ctypes.wintypes as wt
        rc = wt.RECT()
        ctypes.windll.user32.GetWindowRect(hwnd, ctypes.byref(rc))
        return rc.left, rc.top, rc.right, rc.bottom

    def _uia_rect(self, automation_id):
        """Screen rect of a taskbar element (Start / Widgets button) via UI Automation, or None."""
        try:
            if getattr(self, "_uia", None) is None:
                import comtypes
                import comtypes.client
                comtypes.client.GetModule("UIAutomationCore.dll")
                from comtypes.gen.UIAutomationClient import CUIAutomation, IUIAutomation
                self._uia = comtypes.CoCreateInstance(CUIAutomation._reg_clsid_, interface=IUIAutomation,
                                                      clsctx=comtypes.CLSCTX_INPROC_SERVER)
            from comtypes.gen.UIAutomationClient import TreeScope_Descendants
            tb = ctypes.windll.user32.FindWindowW("Shell_TrayWnd", None)
            root = self._uia.ElementFromHandle(tb)
            cond = self._uia.CreatePropertyCondition(30011, automation_id)  # UIA_AutomationIdPropertyId
            el = root.FindFirst(TreeScope_Descendants, cond)
            if not el:
                return None
            r = el.CurrentBoundingRectangle
            if r.right <= r.left:
                return None
            return r.left, r.top, r.right, r.bottom
        except Exception:
            return None

    def _taskbar_buttons_right(self, tb, limit):
        """Right edge of the last taskbar button (Start, Search, apps...) left of `limit`, via UI Automation."""
        try:
            self._uia_rect("StartButton")  # makes sure self._uia exists
            from comtypes.gen.UIAutomationClient import TreeScope_Descendants
            root = self._uia.ElementFromHandle(tb)
            els = root.FindAll(TreeScope_Descendants, self._uia.CreateTrueCondition())
            right = None
            for i in range(els.Length):
                e = els.GetElement(i)
                cls = e.CurrentClassName or ""
                if "TaskListButton" in cls or cls == "ToggleButton":
                    r = e.CurrentBoundingRectangle
                    if r.right > r.left and r.right <= limit:
                        right = r.right if right is None else max(right, r.right)
            return right
        except Exception:
            return None

    def taskbar_geometry(self):
        """Returns (taskbar rect, free gap (left,right) between the last app icon and the tray)."""
        u = ctypes.windll.user32
        tb = u.FindWindowW("Shell_TrayWnd", None)
        if not tb:
            sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
            return (0, sh - 48, sw, sh), (sw - 700, sw - 300)
        tbr = self._rect(tb)
        tray = u.FindWindowExW(tb, None, "TrayNotifyWnd", None)
        right = self._rect(tray)[0] if tray else tbr[2] - 280
        left = self._taskbar_buttons_right(tb, right)
        if left is None:
            left = right - 300
        return tbr, (left, right)

    def place_strip(self):
        import math
        tbr, (gl, gr) = self.taskbar_geometry()
        tb_h = tbr[3] - tbr[1]
        s = min(2.0, (tb_h - 4) / 28, (gr - gl - 16) / self.strip_width())
        s = max(0.75, math.floor(s * 4) / 4)  # quarter steps keep the scaling tidy
        self.strip_scale = s
        w, h = round(self.strip_width() * s), round(28 * s)
        y = tbr[1] + (tb_h - h) // 2
        x = gr - w - 8  # right-aligned against the tray
        geo = f"{w}x{h}+{int(x)}+{int(y)}"
        if geo != getattr(self, "_strip_geo", None):
            self._strip_geo = geo
            self.strip.geometry(geo)
            self.strip_photo = None
        self.strip_y = y

    def _hide_strip_from_taskbar(self):
        try:
            GWL_EXSTYLE, WS_EX_APPWINDOW, WS_EX_TOOLWINDOW = -20, 0x40000, 0x80
            h = ctypes.windll.user32.GetParent(self.strip.winfo_id())
            st = ctypes.windll.user32.GetWindowLongW(h, GWL_EXSTYLE)
            ctypes.windll.user32.SetWindowLongW(h, GWL_EXSTYLE, (st | WS_EX_TOOLWINDOW) & ~WS_EX_APPWINDOW)
        except Exception:
            pass

    def set_taskbar_mode(self, on):
        self.cfg["taskbar"] = bool(on)
        save_cfg(self.cfg)
        if on:
            self._strip_geo = None
            self.place_strip()
            self.root.withdraw()
            self._hide_strip_from_taskbar()
            self.strip.deiconify()
            self.strip_photo = None
        else:
            self.strip.withdraw()
            self.root.deiconify()
            self.root.after(20, self._show_in_taskbar)

    STRIP_CONTROLS = {
        "s_prev": (169, 2, 8, 10), "s_play": (177, 2, 10, 10), "s_pause": (187, 2, 9, 10),
        "s_stop": (196, 2, 9, 10), "s_next": (205, 2, 9, 10), "s_eject": (215, 2, 10, 10),
        "s_pos": (226, 4, 17, 7), "s_min": (244, 3, 9, 9), "s_unshade": (254, 3, 9, 9),
        "s_close": (264, 3, 9, 9), "s_time": (126, 3, 33, 9), "s_vis": (79, 5, 40, 5),
        "s_unshade2": (253, 16, 10, 10), "s_close2": (264, 16, 10, 10),
    }

    # sections removed from the top bar for the narrower widths (in skin pixels)
    STRIP_CUTS = {"full": [], "compact": [(17, 66)], "mini": [(17, 119)]}

    def _cuts(self):
        return self.STRIP_CUTS.get(self.cfg.get("strip_width", "compact"), [])

    def strip_width(self):
        return 275 - sum(b - a for a, b in self._cuts())

    def _cut_row(self, row):
        keep, x0 = [], 0
        for a, b in self._cuts():
            keep.append((x0, a))
            x0 = b
        keep.append((x0, 275))
        out = Image.new("RGB", (sum(b - a for a, b in keep), row.height))
        dx = 0
        for a, b in keep:
            out.paste(row.crop((a, 0, b, row.height)), (dx, 0))
            dx += b - a
        return out

    def _strip_xy(self, e):
        """Mouse position on the strip -> coordinates on the full-width 275px layout."""
        x, y = e.x / self.strip_scale, e.y / self.strip_scale
        if y < 14:
            for a, b in self._cuts():
                if x >= a:
                    x += b - a
        else:
            x += 275 - self.strip_width()  # row 2 is anchored to its right-hand end
        return x, y

    def set_strip_width(self, which):
        self.cfg["strip_width"] = which
        save_cfg(self.cfg)
        self._strip_geo = None
        if self.cfg.get("taskbar"):
            self.place_strip()

    def _strip_hit(self, x, y):
        for name, (cx, cy, cw, ch) in self.STRIP_CONTROLS.items():
            if cx <= x < cx + cw and cy <= y < cy + ch:
                return name
        return None

    def strip_down(self, e):
        x, y = self._strip_xy(e)
        name = self._strip_hit(x, y)
        if name == "s_pos":
            dur = self.media.snapshot()["dur"]
            if dur > 0:
                self.pressed = name
                self.seek_drag = max(0.0, min(1.0, (x - 226) / 17)) * dur
            return
        if name in (None, "s_vis", "s_time"):
            if name == "s_time":
                self.cfg["remaining"] = not self.cfg["remaining"]
            elif name == "s_vis":
                self.cfg["vis"] = 2 if int(self.cfg.get("vis", 0)) == 0 else 0
            return
        self.pressed, self.hover_in = name, True

    def strip_move(self, e):
        x, y = self._strip_xy(e)
        if self.drag:
            tbr, _ = self.taskbar_geometry()
            w = self.strip.winfo_width()
            nx = max(tbr[0], min(tbr[2] - w, e.x_root - self.drag[0]))
            self.strip.geometry(f"+{nx}+{self.strip_y}")
        elif self.pressed == "s_pos":
            dur = self.media.snapshot()["dur"]
            self.seek_drag = max(0.0, min(1.0, (x - 226) / 17)) * dur
        elif self.pressed:
            self.hover_in = self._strip_hit(x, y) == self.pressed

    def strip_up(self, e):
        name, inside = self.pressed, self.hover_in
        self.pressed, self.hover_in = None, False
        if self.drag:
            self.drag = None
            self.cfg["strip_x"] = self.strip.winfo_x()
            save_cfg(self.cfg)
            return
        if name == "s_pos":
            if self.seek_drag is not None:
                self.media.command("seek", self.seek_drag)
            self.seek_drag = None
            return
        if not inside or not name:
            return
        m = self.media.command
        act = name[2:]
        if act == "play":
            m("play")
        elif act == "pause":
            m("toggle")
        elif act in ("prev", "next", "stop"):
            m(act)
        elif act == "eject":
            self.open_spotify()
        elif act in ("unshade", "unshade2"):
            self.set_taskbar_mode(False)
        elif act in ("close", "close2"):
            self.quit()
        elif act == "min":
            self.strip.withdraw()
            self.strip_hidden = True
            self.root.after(15000, self._unhide_strip)

    def _unhide_strip(self):
        if self.cfg.get("taskbar") and self.strip_hidden:
            self.strip_hidden = False
            self.strip.deiconify()

    def strip_double(self, e):
        if e.y / self.strip_scale >= 14:  # double-click the title row: open Spotify
            self.open_spotify()

    def render_strip(self, smooth=False):
        sk = self.skin
        info = self.media.snapshot()
        playing = info["status"] == 4
        img = Image.new("RGB", (275, 28))
        # row 1: main windowshade bar
        self.paste(img, "titlebar", 27, 29, 275, 14, 0, 0)
        for name, sx, sy, px, py in (("s_min", 9, 0, 9, 9), ("s_unshade", 0, 27, 9, 27), ("s_close", 18, 0, 18, 9)):
            x, y = self.STRIP_CONTROLS[name][:2]
            pressed = self.pressed == name and self.hover_in
            self.paste(img, "titlebar", px if pressed else sx, py if pressed else sy, 9, 9, x, y)
        # mini spectrum 38x5
        cols = sk.viscolors
        self._ov = {"time": None, "title": None, "pos": None}
        if int(self.cfg.get("vis", 0)) != 2 and not smooth:
            a = np.array(img.crop((79, 5, 117, 10)))
            for i in range(Analyser.BANDS):
                h = int(round(self.bars[i] * 5 / 16))
                for r in range(5 - h, 5):
                    a[r, i * 2] = cols[2 + int(r * 15 / 4)]
            img.paste(Image.fromarray(a, "RGB"), (79, 5))
        # time
        if info["app"] and info["status"] in (4, 5):
            t = info["pos"] if self.seek_drag is None else self.seek_drag
            neg = bool(self.cfg["remaining"]) and info["dur"] > 0
            if neg:
                t = max(0.0, info["dur"] - t)
            t = int(t)
            mins, secs = min(99, t // 60), t % 60
            if smooth:
                blink = info["status"] == 5 and int(time.time() * 2) % 2 == 0
                self._ov["time"] = "" if blink else ("-" if neg else "") + f"{mins:02d}:{secs:02d}"
            elif not (info["status"] == 5 and int(time.time() * 2) % 2 == 0):
                self.draw_text(img, "-" if neg else " ", 127, 5)
                self.draw_text(img, f"{mins:02d}", 133, 5)
                self.draw_text(img, f"{secs:02d}", 148, 5)
                # the font's 2-char run includes a 1px gap - redraw the skin's colon over it
                self.paste(img, "titlebar", 27 + 145, 29 + 5, 2, 5, 145, 5)
        # mini position bar
        if info["app"] and info["dur"] > 0:
            t = info["pos"] if self.seek_drag is None else self.seek_drag
            frac = max(0.0, min(1.0, t / info["dur"]))
            self._ov["pos"] = frac
            px = 226 + int(round(frac * 14))
            sx = 17 if frac < 0.05 else (23 if frac > 0.95 else 20)
            self.paste(img, "titlebar", sx, 36, 3, 7, px, 4)
        # narrower widths: cut sections out of the top bar
        sw = self.strip_width()
        out = Image.new("RGB", (sw, 28))
        out.paste(self._cut_row(img.crop((0, 0, 275, 14))), (0, 0))
        img = out
        # row 2: playlist windowshade bar with the track title, built at the same width
        self.paste(img, "pledit", 72, 42, 25, 14, 0, 14)
        for x in range(25, sw - 50, 25):
            self.paste(img, "pledit", 72, 57, 25, 14, x, 14)
        self.paste(img, "pledit", 99, 42, 50, 14, sw - 50, 14)
        if info["app"]:
            name = " - ".join(p for p in (info["artist"], info["title"]) if p) or "Spotify"
        else:
            name = "RetroAmp - waiting for Spotify..."
        if self.seek_drag is not None and info["dur"] > 0:
            s, d = int(self.seek_drag), int(info["dur"])
            name = f"seek to: {s // 60}:{s % 60:02d}/{d // 60}:{d % 60:02d}"
        elif self.vol_drag and self.appvol.vol is not None:
            name = f"volume: {int(round(self.appvol.vol * 100))}%"
        width = sw - 40
        if smooth:
            self._ov["title"] = name
            return img
        ti = self.text_image(name)
        if ti.width <= width:
            img.paste(ti, (5, 18))
        else:
            full = self.text_image(name + "  ***  ")
            if self.marquee_tick % 4 == 0:
                self.strip_marquee_off = (self.strip_marquee_off + 5) % full.width
            band = Image.new("RGB", (full.width * 2, 6))
            band.paste(full, (0, 0))
            band.paste(full, (full.width, 0))
            o = self.strip_marquee_off % full.width
            img.paste(band.crop((o, 0, o + width, 6)), (5, 18))
        return img

    # ---- smooth (hi-res) rendering for the taskbar strip
    @staticmethod
    def scale2x(img):
        """Scale2x / EPX pixel-art upscaler: doubles size and rounds off diagonal stair-steps."""
        p = np.array(img)
        pad = np.pad(p, ((1, 1), (1, 1), (0, 0)), mode="edge")
        A, B, C, D = pad[:-2, 1:-1], pad[1:-1, 2:], pad[1:-1, :-2], pad[2:, 1:-1]  # up, right, left, down

        def eq(x, y):
            return np.all(x == y, axis=2)[..., None]

        ca, ab, bd, dc = eq(C, A), eq(A, B), eq(B, D), eq(D, C)
        e0 = np.where(ca & ~dc & ~ab, A, p)
        e1 = np.where(ab & ~ca & ~bd, B, p)
        e2 = np.where(dc & ~bd & ~ca, C, p)
        e3 = np.where(bd & ~ab & ~dc, D, p)
        h, w = p.shape[:2]
        out = np.empty((h * 2, w * 2, 3), dtype=p.dtype)
        out[0::2, 0::2], out[0::2, 1::2], out[1::2, 0::2], out[1::2, 1::2] = e0, e1, e2, e3
        return Image.fromarray(out, "RGB")

    def smooth_scale(self, img, s):
        w, h = img.size
        big = img
        while big.width < w * s - 0.5:
            big = self.scale2x(big)
        tw, th = round(w * s), round(h * s)
        if big.size != (tw, th):
            big = big.resize((tw, th), Image.LANCZOS)
        return big

    def _font(self, files, px):
        key = (files, px)
        cache = self.__dict__.setdefault("_fonts", {})
        if key not in cache:
            from PIL import ImageFont
            f = None
            for name in files:
                try:
                    f = ImageFont.truetype(os.path.join(os.environ.get("WINDIR", "C:/Windows"), "Fonts", name), px)
                    break
                except Exception:
                    continue
            cache[key] = f or ImageFont.load_default()
        return cache[key]

    def _disp_x(self, x):
        """Original 275px layout x -> x on the (possibly cut-down) strip, or None if that part is cut."""
        d = x
        for a, b in self._cuts():
            if x >= b:
                d -= b - a
            elif x >= a:
                return None
        return d

    def _text_colour(self):
        sheet = self.skin.sheets.get("text")
        if sheet is not None:
            a = np.array(sheet.crop((0, 0, 155, 6))).reshape(-1, 3).astype(int)
            bright = a[a.sum(axis=1).argmax()]
            return tuple(int(v) for v in bright)
        return (0, 255, 0)

    def _vector_layer(self, big, s, box, bg, draw_fn):
        """Draw `draw_fn` into a 4x supersampled layer over `box` (strip coords) and composite it."""
        from PIL import ImageDraw
        SS = 4
        x0, y0, x1, y1 = box
        X0, Y0, X1, Y1 = round(x0 * s), round(y0 * s), round(x1 * s), round(y1 * s)
        W, H = X1 - X0, Y1 - Y0
        if W <= 0 or H <= 0:
            return
        layer = Image.new("RGBA", (W * SS, H * SS), (0, 0, 0, 0))
        d = ImageDraw.Draw(layer)
        k = s * SS

        def P(x, y):  # strip coords -> layer pixels
            return ((x - x0) * k, (y - y0) * k)

        draw_fn(d, P, k)
        layer = layer.resize((W, H), Image.LANCZOS)
        base = big.crop((X0, Y0, X1, Y1)).convert("RGBA")
        if bg is not None:
            base = Image.new("RGBA", (W, H), tuple(bg) + (255,))
        base.alpha_composite(layer)
        big.paste(base.convert("RGB"), (X0, Y0))

    def draw_strip_buttons(self, big, s, base):
        gold, gold_dk, gold_pr = (236, 206, 122), (115, 108, 82), (176, 150, 84)
        slot, slot_edge = (39, 39, 62), (116, 116, 139)
        sw = self.strip_width()
        off = self._disp_x(168) - 168  # the cut-down widths shift everything left by the same amount
        bar_bg = base.getpixel((self._disp_x(165), 7))

        def col(name):
            return gold_pr if (self.pressed == name and self.hover_in) else gold

        def transport(d, P, k):
            ow = max(1, round(k * 0.3))

            def poly(pts, name):
                d.polygon([P(x + off, y) for x, y in pts], fill=col(name), outline=gold_dk, width=ow)

            def rect(x0, y0, x1, y1, name, r=0.35):
                d.rounded_rectangle([P(x0 + off, y0), P(x1 + off, y1)], radius=r * k, fill=col(name),
                                    outline=gold_dk, width=ow)
            y0, y1, ym = 4.2, 10.8, 7.5
            rect(169.0, y0, 170.5, y1, "s_prev")
            poly([(175.6, y0), (175.6, y1), (170.9, ym)], "s_prev")
            poly([(177.6, 4.0), (177.6, 11.0), (184.6, ym)], "s_play")
            rect(187.6, y0, 189.9, y1, "s_pause")
            rect(191.3, y0, 193.6, y1, "s_pause")
            rect(197.0, 4.5, 203.5, 10.5, "s_stop", r=0.8)
            poly([(205.8, y0), (205.8, y1), (210.5, ym)], "s_next")
            rect(210.9, y0, 212.4, y1, "s_next")
            poly([(218.6, 4.4), (214.8, 8.3), (222.4, 8.3)], "s_eject")
            rect(214.8, 9.2, 222.4, 10.8, "s_eject", r=0.3)

        self._vector_layer(big, s, (168 + off, 2, 225 + off, 12), bar_bg, transport)

        # mini seek bar
        frac = self._ov.get("pos")

        def seek(d, P, k):
            d.rounded_rectangle([P(226.3 + off, 4.6), P(242.7 + off, 10.4)], radius=1.2 * k, fill=slot,
                                outline=slot_edge, width=max(1, round(k * 0.3)))
            if frac is not None:
                x = 226.6 + off + frac * 12.8
                d.rounded_rectangle([P(x, 4.9), P(x + 3.2, 10.1)], radius=0.9 * k,
                                    fill=gold_pr if self.pressed == "s_pos" else gold,
                                    outline=gold_dk, width=max(1, round(k * 0.25)))

        panel = base.getpixel((self._disp_x(243), 7))
        self._vector_layer(big, s, (226 + off, 4, 243 + off, 11), panel, seek)

        # window buttons: minimise, restore (unshade) and close, on both rows
        def wbutton(cx, cy, kind, name, bgc):
            def fn(d, P, k):
                d.rounded_rectangle([P(cx - 4, cy - 4), P(cx + 4, cy + 4)], radius=1.6 * k,
                                    fill=(60, 60, 92) if (self.pressed == name and self.hover_in) else slot,
                                    outline=slot_edge, width=max(1, round(k * 0.3)))
                w = max(1, round(k * 0.75))
                c = gold
                if kind == "min":
                    d.line([P(cx - 2, cy + 1.6), P(cx + 2, cy + 1.6)], fill=c, width=w)
                elif kind == "restore":
                    d.rectangle([P(cx - 2, cy - 1.8), P(cx + 2, cy + 1.8)], outline=c, width=max(1, round(k * 0.6)))
                    d.line([P(cx - 2, cy - 1.4), P(cx + 2, cy - 1.4)], fill=c, width=w)
                else:
                    d.line([P(cx - 1.9, cy - 1.9), P(cx + 1.9, cy + 1.9)], fill=c, width=w)
                    d.line([P(cx - 1.9, cy + 1.9), P(cx + 1.9, cy - 1.9)], fill=c, width=w)
            self._vector_layer(big, s, (cx - 4.5, cy - 4.5, cx + 4.5, cy + 4.5), bgc, fn)

        r1 = base.getpixel((self._disp_x(243), 7))
        for x, kind, name in ((244, "min", "s_min"), (254, "restore", "s_unshade"), (264, "close", "s_close")):
            wbutton(x + off + 4.5, 7.5, kind, name, r1)
        r2 = base.getpixel((sw - 50 + 38, 14 + 7))
        self._vector_layer(big, s, (sw - 50 + 29, 14 + 2.5, sw - 1.5, 14 + 11.5), r2, lambda d, P, k: None)
        wbutton(sw - 50 + 33.5, 14 + 7, "restore", "s_unshade2", r2)
        wbutton(sw - 50 + 43.5, 14 + 7, "close", "s_close2", r2)

    def _draw_skin_font_overlay(self, big, s, base):
        """Title and time in the skin's own bitmap font, at an adjustable size."""
        ts = s * float(self.cfg.get("strip_text", 0.75))  # text scale in screen px per skin px

        def up(im):
            tw, th = max(1, round(im.width * ts)), max(1, round(im.height * ts))
            if abs(ts - round(ts)) < 0.01:
                return im.resize((tw, th), Image.NEAREST)
            # in-between sizes: pixel-multiply then box-average down, so letters stay even
            k = int(ts * 2 + 0.999)
            return im.resize((im.width * k, im.height * k), Image.NEAREST).resize((tw, th), Image.BOX)

        # time, centred in the shade bar's black time box
        t = self._ov.get("time")
        tx = self._disp_x(127)
        if t is not None and tx is not None:
            X0, Y0, X1, Y1 = round(tx * s), round(5 * s), round((tx + 31) * s), round(11 * s)
            box = Image.new("RGB", (X1 - X0, Y1 - Y0), (0, 0, 0))
            if t:
                ti = up(self.text_image(t))
                box.paste(ti, ((box.width - ti.width) // 2, (box.height - ti.height) // 2))
            big.paste(box, (X0, Y0))
        # title, scrolled one screen pixel at a time
        name = self._ov.get("title")
        if name is not None:
            sw = self.strip_width()
            x0, y0 = round(5 * s), round(17 * s)
            w, h = round((sw - 40) * s), round(9 * s)
            band = Image.new("RGB", (w, h), (0, 0, 0))
            ti = up(self.text_image(name))
            ty = (h - ti.height) // 2
            if ti.width <= w:
                self.strip_marquee_off = 0
                band.paste(ti, (0, ty))
            else:
                full = up(self.text_image(name + "  ***  "))
                self.strip_marquee_off = (self.strip_marquee_off + max(1, round(s / 2))) % full.width
                o = self.strip_marquee_off
                band.paste(full, (-o, ty))
                band.paste(full, (full.width - o, ty))
            big.paste(band, (x0, y0))

    def draw_strip_overlay(self, big, s, base=None):
        from PIL import ImageDraw
        if base is not None:
            self.draw_strip_buttons(big, s, base)
        d = ImageDraw.Draw(big)
        green = self._text_colour()
        cols = self.skin.viscolors
        # spectrum, drawn at full resolution
        vx = self._disp_x(79)
        if vx is not None and int(self.cfg.get("vis", 0)) != 2:
            x0, y0, w, h = round(vx * s), round(5 * s), round(38 * s), round(5 * s)
            a = np.zeros((h, w, 3), dtype=np.uint8)
            a[:, :] = cols[0]
            bw = w / Analyser.BANDS
            for i in range(Analyser.BANDS):
                bh = int(round(self.bars[i] / 16 * h))
                xa = int(i * bw)
                xb = max(xa + 1, int((i + 1) * bw) - 1)
                for r in range(h - bh, h):
                    a[r, xa:xb] = cols[2 + int(r / max(1, h - 1) * 15)]
            big.paste(Image.fromarray(a, "RGB"), (x0, y0))
        if self.cfg.get("skin_font", True) and base is not None:
            self._draw_skin_font_overlay(big, s, base)
            return
        # time (blank the skin's own colon and draw "mm:ss")
        t = self._ov.get("time")
        tx = self._disp_x(127)
        if t is not None and tx is not None:
            x0, y0, x1, y1 = round(tx * s), round(5 * s), round((tx + 31) * s), round(11 * s)
            d.rectangle((x0, y0, x1 - 1, y1 - 1), fill=(0, 0, 0))
            if t:
                f = self._font(("consolab.ttf", "lucon.ttf"), max(8, round(6.6 * s)))
                tw = d.textlength(t, font=f)
                d.text(((x0 + x1) / 2 - tw / 2, (y0 + y1) / 2), t, font=f, fill=green, anchor="lm")
        # title, with smooth pixel-by-pixel scrolling
        name = self._ov.get("title")
        if name is not None:
            sw = self.strip_width()
            x0, y0 = round(4 * s), round(17 * s)
            w, h = round((sw - 39) * s), round(9 * s)
            f = self._font(("segoeuib.ttf", "arialbd.ttf"), max(8, round(7.2 * s)))
            band = Image.new("RGB", (w, h), (0, 0, 0))
            bd = ImageDraw.Draw(band)
            tw = bd.textlength(name, font=f)
            if tw <= w - 4:
                self.strip_marquee_off = 0
                bd.text((2, h / 2), name, font=f, fill=green, anchor="lm")
            else:
                gap = "   \u2022   "
                loop = bd.textlength(name + gap, font=f)
                self.strip_marquee_off = (self.strip_marquee_off + max(1, round(s / 2))) % max(1, int(loop))
                o = self.strip_marquee_off
                bd.text((2 - o, h / 2), name + gap + name + gap, font=f, fill=green, anchor="lm")
            big.paste(band, (x0, y0))

    def _fullscreen_app_active(self):
        """True when the foreground window covers its whole monitor (video, game)."""
        try:
            u = ctypes.windll.user32
            fg = u.GetForegroundWindow()
            if not fg or fg == self._hwnd():
                return False
            cls = ctypes.create_unicode_buffer(64)
            u.GetClassNameW(fg, cls, 64)
            if cls.value in ("Progman", "WorkerW", "Shell_TrayWnd"):
                return False
            l, t, r, b = self._rect(fg)
            sw, sh = u.GetSystemMetrics(0), u.GetSystemMetrics(1)
            return l <= 0 and t <= 0 and r >= sw and b >= sh
        except Exception:
            return False

    def keep_on_taskbar(self):
        try:
            self._keep_on_taskbar()
        except Exception as ex:
            print("keep_on_taskbar:", ex, file=sys.stderr)
        self.root.after(400, self.keep_on_taskbar)

    def _keep_on_taskbar(self):
        if self.cfg.get("taskbar") and not self.strip_hidden:
            if self._fullscreen_app_active():
                if self.strip.state() != "withdrawn":
                    self.strip.withdraw()
            else:
                if self.strip.state() == "withdrawn":
                    self.strip.deiconify()
                self._place_count = getattr(self, "_place_count", 0) + 1
                if self._place_count % 5 == 0:  # follow the Start button as taskbar icons come and go
                    self.place_strip()
                try:  # the taskbar raises itself when clicked; push back on top of it
                    h = ctypes.windll.user32.GetParent(self.strip.winfo_id())
                    ctypes.windll.user32.SetWindowPos(h, HWND_TOPMOST, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010)
                except Exception:
                    pass

    @staticmethod
    def _scaled(img, s):
        if s == 1:
            return img
        w, h = img.size
        if s == int(s):
            return img.resize((int(w * s), int(h * s)), Image.NEAREST)
        # pixel-multiply first, then smooth down: keeps pixel art crisp at in-between sizes
        k = int(s) + 1
        return img.resize((w * k, h * k), Image.NEAREST).resize((round(w * s), round(h * s)), Image.LANCZOS)

    def tick(self):
        try:
            mode = int(self.cfg.get("vis", 0))
            self.samples = self.audio.get() if mode != 2 else None
            self.update_bars(self.samples if mode == 0 else None)
            self.marquee_tick += 1
            if self.cfg.get("taskbar"):
                if self.strip.state() != "withdrawn":
                    if self.cfg.get("smooth", True):
                        base = self.render_strip(smooth=True)
                        img = self.smooth_scale(base, self.strip_scale)
                        self.draw_strip_overlay(img, self.strip_scale, base)
                    else:
                        img = self._scaled(self.render_strip(), self.strip_scale)
                    if self.strip_photo is None or self.strip_photo.width() != img.width:
                        self.strip_photo = ImageTk.PhotoImage(img)
                        self.strip_label.configure(image=self.strip_photo)
                    else:
                        self.strip_photo.paste(img)
            else:
                img = self._scaled(self.render(), float(self.cfg["scale"]))
                if self.photo is None or self.photo.width() != img.width:
                    self.photo = ImageTk.PhotoImage(img)
                    self.label.configure(image=self.photo)
                else:
                    self.photo.paste(img)
        except Exception as ex:  # never let a drawing glitch kill the window
            print("render error:", ex, file=sys.stderr)
        self.root.after(33, self.tick)

    def run(self):
        self.root.mainloop()


def main():
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass
    # single instance
    ctypes.windll.kernel32.CreateMutexW(None, False, "RetroAmpSingleInstance")
    if ctypes.windll.kernel32.GetLastError() == 183:
        return
    Player().run()


if __name__ == "__main__":
    main()
