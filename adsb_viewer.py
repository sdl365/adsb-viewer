#!/usr/bin/env python3
"""ADS-B Viewer: shows aircraft near you using public ADS-B feeds."""
import json
import math
import os
import re
import sys
import time
from collections import OrderedDict
from pathlib import Path

from PyQt5.QtCore import (QEvent, QLocale, QPointF, QRectF, Qt, QTimer,
                          QUrl, QUrlQuery, pyqtSignal)
from PyQt5.QtGui import (QColor, QFont, QFontMetrics, QIcon, QImage, QKeySequence,
                         QLinearGradient, QPainter, QPainterPath, QPen, QPixmap, QPolygonF)
from PyQt5.QtNetwork import (QNetworkAccessManager, QNetworkDiskCache,
                             QNetworkReply, QNetworkRequest)
from PyQt5.QtWidgets import (QApplication, QCheckBox, QComboBox, QDialog,
                             QDialogButtonBox, QDoubleSpinBox, QFormLayout,
                             QHBoxLayout, QLabel, QLineEdit, QListWidget,
                             QListWidgetItem, QMainWindow, QPushButton,
                             QShortcut, QSizePolicy, QSpinBox, QToolBar, QVBoxLayout,
                             QWidget)

APP = "adsb-viewer"
VERSION = "1.5"          # bump on every release and add an entry to CHANGELOG.md
USER_AGENT = b"adsb-viewer/1.0 (personal desktop app)"
if sys.platform == "win32":
    CONFIG = Path(os.environ.get("APPDATA") or Path.home()) / APP / "settings.json"
    CACHE = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / APP
else:
    CONFIG = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / APP / "settings.json"
    CACHE = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / APP

# Free feeds that need no API key. If one fails, the next is tried.
FEEDS = [
    ("adsb.fi", "https://opendata.adsb.fi/api/v3/lat/{lat}/lon/{lon}/dist/{dist}"),
    ("adsb.lol", "https://api.adsb.lol/v2/point/{lat}/{lon}/{dist}"),
]
# Your own receivers (PiAware / dump1090 / readsb / tar1090) on the local network. Their
# aircraft are added on top of the online services, which are always used, so the map
# still works anywhere. Each address in the list is tried in turn and the first that
# answers is used, so one list works on whichever network the computer is on.
DATA_SOURCES = {"internet": "Online services (adsb.fi, adsb.lol)",
                "receiver": "Online services plus my receivers"}
RECEIVER_PATHS = (":8080/data/aircraft.json",            # PiAware / dump1090-fa
                  "/tar1090/data/aircraft.json",         # ADS-B Exchange image, tar1090
                  "/data/aircraft.json", ":8080/aircraft.json")
RECEIVER_RETRY_SECONDS = 60     # when no receiver answers, how often to look again
RECEIVER_TIMEOUT_MS = 3000
MAX_RADIUS_NM = 249      # the feeds stop at 250, and we ask for 1 nm extra
STALE_SECONDS = 60       # never show positions older than this
EARTH_NM = 3440.065
EARTH_CIRC_NM = 2 * math.pi * EARTH_NM

# name: (distance unit, per nm, altitude unit, per ft, speed unit, per knot)
UNITS = {
    "US (miles, feet, mph)": ("mi", 1.150779, "ft", 1.0, "mph", 1.150779),
    "Aviation (nautical miles, feet, knots)": ("nm", 1.0, "ft", 1.0, "kt", 1.0),
    "Metric (km, metres, km/h)": ("km", 1.852, "m", 0.3048, "km/h", 1.852),
}

# NOAA MRMS quality-controlled radar mosaic (continental US), from the National Weather
# Service. Clutter and clear-air echoes are removed. Updated every 2 minutes; no key needed.
RADAR_WMS = ("https://opengeo.ncep.noaa.gov/geoserver/conus/conus_bref_qcd/ows?service=WMS"
             "&version=1.3.0&request=GetMap&layers=conus_bref_qcd&styles=&format=image/png"
             "&transparent=true&crs=EPSG:3857&width=256&height=256&bbox={bbox}")
RADAR_SECONDS = 120
RADAR_MAX_ZOOM = 10      # finer zooms only enlarge the same ~1 km radar data
RADAR_OPACITY = 0.6
# Radar colour for each 5 dBZ band (taken from the MRMS layer's colour ramp), with a
# plain-English label for some bands.
RADAR_BANDS = [
    (5, "#435e9f", ""), (10, "#5dabce", "Very light"), (15, "#52d5a2", ""),
    (20, "#0fd617", "Light"), (25, "#0b890f", ""), (30, "#095f09", "Moderate"),
    (35, "#fadf00", ""), (40, "#eab42d", "Heavy"), (45, "#feb101", ""),
    (50, "#a41011", "Intense"), (55, "#b00000", ""), (60, "#e377fc", "Hail likely"),
    (65, "#fe75ff", ""), (70, "#5b00d3", ""),
]


def radar_url(z, x, y):
    """WMS request for one map tile, in Web Mercator metres."""
    half = 20037508.342789244
    w = 2 * half / 2 ** z
    bbox = f"{-half + x * w:.2f},{half - (y + 1) * w:.2f},{-half + (x + 1) * w:.2f},{half - y * w:.2f}"
    return RADAR_WMS.format(bbox=bbox)

ARROW_SIZES = {"Small": 1.2, "Medium": 1.7, "Large": 2.7}

DEFAULTS = {
    "lat": None, "lon": None, "place": "",
    "radius_nm": 25 / 1.150779,   # 25 miles
    "units": "US (miles, feet, mph)",
    "refresh_s": 5,
    "show_map": True,
    "show_radar": False,
    "show_sources": True,
    "data_source": "internet",
    "receivers": "piaware.local, adsbexchange.local",
    "arrow_size": "Medium",
    "show_callsign": True, "show_altitude": True, "show_speed": True,
}

BG = QColor("#10151c")
INK = QColor("#e8edf3")
MUTED = QColor("#9aa7b5")
GROUND = QColor("#a0a0a0")
HOME = QColor("#d6003c")
SOURCE_COLORS = {"ok": QColor("#3ddc84"), "standby": QColor("#9aa7b5"), "error": QColor("#ffa62b")}
ALT_STOPS = [(0, "#ff5a36"), (5000, "#ffa62b"), (10000, "#f5e642"),
             (20000, "#4fd66b"), (30000, "#3fb8ff"), (40000, "#d77bff")]
ALT_STOPS = [(ft, QColor(c)) for ft, c in ALT_STOPS]


# ---------- settings ----------

def load_settings():
    s = dict(DEFAULTS)
    try:
        saved = json.loads(CONFIG.read_text())
        for key, default in DEFAULTS.items():
            v = saved.get(key)
            if v is None:
                continue
            if key in ("lat", "lon", "radius_nm"):
                s[key] = float(v)
            else:
                s[key] = type(default)(v)
    except FileNotFoundError:
        pass
    except (OSError, ValueError, TypeError, AttributeError) as e:
        print(f"Ignoring unreadable settings in {CONFIG}: {e}", file=sys.stderr)
        s = dict(DEFAULTS)
    if s["units"] not in UNITS:
        s["units"] = DEFAULTS["units"]
    if s["data_source"] not in DATA_SOURCES:
        s["data_source"] = "internet"
    if s["arrow_size"] not in ARROW_SIZES:
        s["arrow_size"] = DEFAULTS["arrow_size"]
    s["radius_nm"] = min(max(s["radius_nm"], 1.0), MAX_RADIUS_NM)
    s["refresh_s"] = min(max(s["refresh_s"], 2), 60)
    if s["lat"] is None or s["lon"] is None or abs(s["lat"]) > 85 or abs(s["lon"]) > 180:
        s["lat"] = s["lon"] = None
    return s


def save_settings(s):
    CONFIG.parent.mkdir(parents=True, exist_ok=True)
    tmp = CONFIG.with_suffix(".tmp")
    tmp.write_text(json.dumps(s, indent=2))
    tmp.replace(CONFIG)


# ---------- geometry ----------

def project(lat, lon):
    """Web Mercator, with the whole world spanning 0..1."""
    lat = max(-85.05, min(85.05, lat))
    return (lon + 180) / 360, (1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2


def distance_bearing(lat1, lon1, lat2, lon2):
    """Great-circle distance (nm) and initial bearing (degrees)."""
    p1, p2, dl = math.radians(lat1), math.radians(lat2), math.radians(lon2 - lon1)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    dist = 2 * EARTH_NM * math.asin(min(1, math.sqrt(a)))
    brg = math.atan2(math.sin(dl) * math.cos(p2),
                     math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl))
    return dist, math.degrees(brg) % 360


def destination(lat, lon, dist_nm, bearing):
    p, d, b = math.radians(lat), dist_nm / EARTH_NM, math.radians(bearing)
    p2 = math.asin(math.sin(p) * math.cos(d) + math.cos(p) * math.sin(d) * math.cos(b))
    l2 = math.radians(lon) + math.atan2(math.sin(b) * math.sin(d) * math.cos(p),
                                        math.cos(d) - math.sin(p) * math.sin(p2))
    return math.degrees(p2), (math.degrees(l2) + 540) % 360 - 180


def altitude_color(alt):
    if alt == "ground":
        return GROUND
    if alt is None:
        return INK
    if alt <= ALT_STOPS[0][0]:
        return ALT_STOPS[0][1]
    for (a, ca), (b, cb) in zip(ALT_STOPS, ALT_STOPS[1:]):
        if alt <= b:
            t = (alt - a) / (b - a)
            return QColor(*(round(x + (y - x) * t) for x, y in
                            zip(ca.getRgb()[:3], cb.getRgb()[:3])))
    return ALT_STOPS[-1][1]


# ---------- aircraft data ----------

def number(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def parse_aircraft(data, lat, lon, radius_nm):
    """Turn a feed response into aircraft dicts inside the radius, nearest first."""
    out = []
    for a in data.get("ac") or data.get("aircraft") or []:
        plat, plon = number(a.get("lat")), number(a.get("lon"))
        if plat is None or plon is None or (number(a.get("seen_pos")) or 0) > STALE_SECONDS:
            continue
        dist, brg = distance_bearing(lat, lon, plat, plon)
        if dist > radius_nm:
            continue
        alt = a.get("alt_baro")
        if alt != "ground":
            alt = number(alt)
            if alt is None:
                alt = number(a.get("alt_geom"))
        heading = next((h for h in (number(a.get(k)) for k in
                        ("track", "true_heading", "mag_heading")) if h is not None), None)
        rate = number(a.get("baro_rate"))
        out.append({
            "hex": str(a.get("hex", "")), "lat": plat, "lon": plon,
            "callsign": str(a.get("flight") or "").strip(),
            "reg": str(a.get("r") or ""), "type": str(a.get("t") or ""),
            "desc": str(a.get("desc") or ""), "squawk": str(a.get("squawk") or ""),
            "alt": alt, "speed": number(a.get("gs")), "heading": heading,
            "rate": rate if rate is not None else number(a.get("geom_rate")),
            "dist": dist, "bearing": brg,
            "age": number(a.get("seen_pos")) or 0.0,
        })
    out.sort(key=lambda a: a["dist"])
    return out


def receiver_candidates(text):
    """URLs to try for what the user typed: a full URL, host:port, or just a host/IP."""
    text = text.strip()
    if not text:
        return []
    if "://" not in text:
        text = "http://" + text
    url = QUrl(text)
    if url.path() not in ("", "/") or url.port() != -1:
        if url.path() in ("", "/"):
            url.setPath("/data/aircraft.json")
        return [url.toString()]
    base = text.rstrip("/")
    return [base + p for p in RECEIVER_PATHS]


# Errors meaning the receiver itself is absent, so its other paths need not be tried.
UNREACHABLE = (QNetworkReply.HostNotFoundError, QNetworkReply.TimeoutError,
               QNetworkReply.OperationCanceledError, QNetworkReply.ConnectionRefusedError)


def failure_reason(reply):
    """A few plain words for why a server could not be used."""
    code = reply.attribute(QNetworkRequest.HttpStatusCodeAttribute)
    if code and int(code) >= 400:
        return "too many requests" if int(code) == 429 else f"server error {code}"
    return {QNetworkReply.NoError: "unreadable data",
            QNetworkReply.HostNotFoundError: "not found",
            QNetworkReply.ConnectionRefusedError: "connection refused",
            QNetworkReply.TimeoutError: "no answer",
            QNetworkReply.OperationCanceledError: "no answer",
            }.get(reply.error(), "connection failed")


def split_receivers(text):
    return [t for t in re.split(r"[\s,;]+", text.strip()) if t]


def receiver_sources(text):
    """(name, url) for every URL to try, for every address in the list, in order."""
    out = []
    for address in split_receivers(text):
        host = QUrl(address if "://" in address else "http://" + address).host() or address
        out += [(f"Receiver {host}", url) for url in receiver_candidates(address)]
    return out


def request(url, timeout_ms=12000):
    r = QNetworkRequest(QUrl(url) if isinstance(url, str) else url)
    r.setRawHeader(b"User-Agent", USER_AGENT)
    r.setAttribute(QNetworkRequest.FollowRedirectsAttribute, True)
    r.setTransferTimeout(timeout_ms)
    return r


# ---------- map ----------

class MapView(QWidget):
    TILE_LIMIT = 300

    def __init__(self, settings):
        super().__init__()
        self.s = settings
        self.aircraft = []
        self.selected = None          # hex code of the clicked aircraft
        self.message = ""
        self.sources = []             # (state, server name, status text) for the Sources panel
        self.hidden_labels = 0
        self.manual = False           # True once the user pans or zooms
        self.center = (0.5, 0.5)
        self.scale = 256.0            # pixels across the whole world
        self.drag = None
        self.tiles = OrderedDict()
        self.loading = {}             # tile key -> reply
        self.failed = {}
        self.net = QNetworkAccessManager(self)
        cache = QNetworkDiskCache(self)
        cache.setCacheDirectory(str(CACHE / "tiles"))
        cache.setMaximumCacheSize(100 * 1024 * 1024)
        self.net.setCache(cache)
        # One permanent handler. A lambda per reply can be freed by PyQt while
        # it is still running, which crashes the program.
        self.net.finished.connect(self.tile_done)
        # Radar has its own uncached connection, since it changes every few minutes.
        self.radar = OrderedDict()    # tile key -> (time slot, pixmap)
        self.radar_loading = {}
        self.radar_failed = {}
        self.radar_net = QNetworkAccessManager(self)
        self.radar_net.finished.connect(self.radar_done)
        self.radar_timer = QTimer(self)
        self.radar_timer.timeout.connect(self.radar_tick)
        self.radar_timer.start(60 * 1000)
        self.setMinimumSize(420, 320)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.fit()

    # view
    @property
    def located(self):
        return self.s["lat"] is not None

    def fit(self):
        """Centre on the user's location with the radius circle filling the window."""
        self.manual = False
        if self.located:
            self.center = project(self.s["lat"], self.s["lon"])
            r = self.s["radius_nm"] / (EARTH_CIRC_NM * math.cos(math.radians(self.s["lat"])))
            self.scale = min(self.width(), self.height()) * 0.46 / r
        self.update()

    def to_screen(self, lat, lon):
        x, y = project(lat, lon)
        dx = (x - self.center[0] + 0.5) % 1 - 0.5
        return QPointF(self.width() / 2 + dx * self.scale,
                       self.height() / 2 + (y - self.center[1]) * self.scale)

    def resizeEvent(self, _):
        if not self.manual:
            self.fit()

    def wheelEvent(self, e):
        self.zoom(1.25 ** (e.angleDelta().y() / 120), e.pos())

    def zoom(self, factor, pos=None):
        if not self.located:
            return
        new = max(1500.0, min(256 * 2.0 ** 18, self.scale * factor))
        ox = (pos.x() if pos else self.width() / 2) - self.width() / 2
        oy = (pos.y() if pos else self.height() / 2) - self.height() / 2
        k = 1 / self.scale - 1 / new
        self.center = ((self.center[0] + ox * k) % 1,
                       min(1.0, max(0.0, self.center[1] + oy * k)))
        self.scale = new
        self.manual = True
        self.update()

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self.drag = (e.pos(), self.center, False)

    def mouseMoveEvent(self, e):
        if not self.drag or not self.located:
            return
        start, c, moved = self.drag
        d = e.pos() - start
        if moved or d.manhattanLength() > 6:
            self.drag = (start, c, True)
            self.manual = True
            self.center = ((c[0] - d.x() / self.scale) % 1,
                           min(1.0, max(0.0, c[1] - d.y() / self.scale)))
            self.update()

    def mouseReleaseEvent(self, e):
        if e.button() != Qt.LeftButton or not self.drag:
            return
        moved, self.drag = self.drag[2], None
        if moved:
            return
        best, best_d = None, max(22, 19 * ARROW_SIZES[self.s["arrow_size"]])
        for a in self.aircraft:
            p = self.to_screen(a["lat"], a["lon"]) - QPointF(e.pos())
            d = math.hypot(p.x(), p.y())
            if d < best_d:
                best, best_d = a["hex"], d
        self.selected = best
        self.update()

    # tiles
    def tile(self, z, x, y):
        key = (z, x, y)
        if key in self.tiles:
            self.tiles.move_to_end(key)
            return self.tiles[key]
        if key not in self.loading and time.monotonic() > self.failed.get(key, 0):
            r = request(f"https://tile.openstreetmap.org/{z}/{x}/{y}.png")
            r.setAttribute(QNetworkRequest.CacheLoadControlAttribute, QNetworkRequest.PreferCache)
            self.loading[key] = self.net.get(r)
        return None

    def tile_done(self, reply):
        key = next((k for k, v in self.loading.items() if v is reply), None)
        if key is None:
            return
        del self.loading[key]
        img = QImage()
        if reply.error() == QNetworkReply.NoError and img.loadFromData(reply.readAll()):
            # Dark greyscale, so that colour on the map only ever means altitude.
            img = img.convertToFormat(QImage.Format_Grayscale8)
            img.invertPixels()
            self.tiles[key] = QPixmap.fromImage(img)
            self.failed.pop(key, None)
            while len(self.tiles) > self.TILE_LIMIT:
                self.tiles.popitem(last=False)
        else:
            self.failed[key] = time.monotonic() + 30
        reply.deleteLater()
        self.update()

    @staticmethod
    def radar_slot():
        return int(time.time() // RADAR_SECONDS)

    def radar_tick(self):
        if self.s["show_radar"] and self.located:
            self.update()             # repainting requests any tiles that are out of date

    def radar_tile(self, z, x, y):
        key = (z, x, y)
        have = self.radar.get(key)
        if have:
            self.radar.move_to_end(key)
        fresh = have and have[0] == self.radar_slot()
        if (not fresh and key not in self.radar_loading
                and time.monotonic() > self.radar_failed.get(key, 0)):
            r = request(radar_url(z, x, y))
            r.setAttribute(QNetworkRequest.CacheLoadControlAttribute, QNetworkRequest.AlwaysNetwork)
            r.setAttribute(QNetworkRequest.CacheSaveControlAttribute, False)
            self.radar_loading[key] = (self.radar_slot(), self.radar_net.get(r))
        return have[1] if have else None   # keep showing the old image until the new one arrives

    def radar_done(self, reply):
        key = next((k for k, v in self.radar_loading.items() if v[1] is reply), None)
        if key is None:
            return
        slot = self.radar_loading.pop(key)[0]
        img = QImage()
        if reply.error() == QNetworkReply.NoError and img.loadFromData(reply.readAll()):
            self.radar[key] = (slot, QPixmap.fromImage(img))
            self.radar_failed.pop(key, None)
            while len(self.radar) > self.TILE_LIMIT:
                self.radar.popitem(last=False)
        else:
            self.radar_failed[key] = time.monotonic() + 60
        reply.deleteLater()
        self.update()

    def draw_tiles(self, p, get=None, max_zoom=19, opacity=0.5):
        get = get or self.tile
        z = max(0, min(max_zoom, round(math.log2(self.scale / 256))))
        n = 2 ** z
        size = self.scale / n
        left = self.center[0] * n - self.width() / 2 / size
        top = self.center[1] * n - self.height() / 2 / size
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        # Place tiles on whole screen pixels, or display scaling leaves seams between them.
        dpr = self.devicePixelRatioF()
        px = size * dpr
        p.save()
        p.scale(1 / dpr, 1 / dpr)
        p.setOpacity(opacity)
        for ty in range(max(0, math.floor(top)), min(n, math.floor(top + self.height() / size) + 1)):
            for tx in range(math.floor(left), math.floor(left + self.width() / size) + 1):
                pm = get(z, tx % n, ty)
                if pm:
                    x0, y0 = round((tx - left) * px), round((ty - top) * px)
                    x1, y1 = round((tx + 1 - left) * px), round((ty + 1 - top) * px)
                    p.drawPixmap(x0, y0, x1 - x0, y1 - y0, pm)
        p.restore()

    # painting
    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.fillRect(self.rect(), BG)
        if not self.located:
            p.setPen(INK)
            p.drawText(self.rect(), Qt.AlignCenter, "Open Settings to enter your location.")
            return
        if self.s["show_map"]:
            self.draw_tiles(p)
        if self.s["show_radar"]:
            self.draw_tiles(p, self.radar_tile, RADAR_MAX_ZOOM, RADAR_OPACITY)
        self.draw_rings(p)
        self.draw_home(p)
        self.draw_aircraft(p)
        self.draw_legend(p)
        if self.s["show_radar"]:
            self.draw_radar_legend(p)
        if self.s["show_sources"] and self.sources:
            self.draw_sources(p)
        self.draw_details(p)
        if self.message:
            self.box(p, [self.message], QPointF(self.width() / 2, 12), center=True)
        credits = []
        if self.s["show_map"]:
            credits.append("Map © OpenStreetMap contributors")
        if self.s["show_radar"]:
            credits.append("Radar: NOAA MRMS")
        if credits:
            p.setFont(self.sized(8))
            p.setPen(MUTED)
            p.drawText(self.rect().adjusted(0, 0, -6, -4), Qt.AlignRight | Qt.AlignBottom,
                       "  ·  ".join(credits))

    def sized(self, pt, bold=False):
        f = QFont(self.font())
        f.setPointSizeF(pt)
        f.setBold(bold)
        return f

    def draw_rings(self, p):
        s = self.s
        dunit, per_nm = UNITS[s["units"]][:2]
        shown = s["radius_nm"] * per_nm
        step = next(st for st in (1, 2, 5, 10, 20, 25, 50, 100, 200) if shown / st <= 5)
        rings = [i * step for i in range(1, math.ceil(shown / step)) if shown - i * step > step * 0.3]
        p.setFont(self.sized(8))
        p.setBrush(Qt.NoBrush)
        for value in rings + [shown]:
            outer = value == shown
            p.setPen(QPen(QColor(210, 225, 240, 190 if outer else 80), 1.6 if outer else 1))
            nm = value / per_nm
            p.drawPolygon(QPolygonF([self.to_screen(*destination(s["lat"], s["lon"], nm, b))
                                     for b in range(0, 360, 4)]))
            at = self.to_screen(*destination(s["lat"], s["lon"], nm, 180))
            p.setPen(MUTED)
            p.drawText(at + QPointF(4, -4), f"{value:g} {dunit}" if not outer else f"{value:.4g} {dunit}")

    def draw_home(self, p):
        """Map pin whose tip is exactly on the user's location."""
        pin = QPainterPath(QPointF(0, 0))
        pin.cubicTo(QPointF(-3, -9), QPointF(-11, -13), QPointF(-11, -21))
        pin.arcTo(QRectF(-11, -32, 22, 22), 180, -180)
        pin.cubicTo(QPointF(11, -13), QPointF(3, -9), QPointF(0, 0))
        p.save()
        p.translate(self.to_screen(self.s["lat"], self.s["lon"]))
        p.setPen(QPen(QColor(0, 0, 0, 200), 4))     # dark edge, visible on light maps
        p.setBrush(HOME)
        p.drawPath(pin)
        p.setPen(QPen(QColor("white"), 1.8))
        p.drawPath(pin)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("white"))
        p.drawEllipse(QPointF(0, -21), 4, 4)
        p.restore()

    ARROW = QPolygonF([QPointF(0, -14), QPointF(8, -2), QPointF(2.8, -2), QPointF(2.8, 12),
                       QPointF(-2.8, 12), QPointF(-2.8, -2), QPointF(-8, -2)])

    def label_lines(self, a):
        s, lines, second = self.s, [], []
        if s["show_callsign"]:
            lines.append(a["callsign"] or a["reg"] or a["hex"].upper())
        if s["show_altitude"]:
            second.append(self.fmt_alt(a["alt"]) + self.trend(a))
        if s["show_speed"]:
            second.append(self.fmt_speed(a["speed"]))
        if second:
            lines.append("  ".join(second))
        return lines

    @staticmethod
    def trend(a):
        if a["rate"] is None or a["alt"] in (None, "ground") or abs(a["rate"]) < 300:
            return ""
        return " ↑" if a["rate"] > 0 else " ↓"

    def fmt_alt(self, alt):
        if alt == "ground":
            return "ground"
        _, _, unit, k, _, _ = UNITS[self.s["units"]]
        return "alt ?" if alt is None else f"{round(alt * k):,} {unit}"

    def fmt_speed(self, gs):
        unit, k = UNITS[self.s["units"]][4:]
        return "speed ?" if gs is None else f"{round(gs * k)} {unit}"

    def draw_aircraft(self, p):
        view = QRectF(self.rect())
        k = ARROW_SIZES[self.s["arrow_size"]]
        shown = [(a, self.to_screen(a["lat"], a["lon"])) for a in self.aircraft]
        shown = [(a, q) for a, q in shown if view.contains(q)]
        # Farthest first, so nearer aircraft end up on top.
        for a, q in reversed(shown):
            p.save()
            p.translate(q)
            p.scale(k, k)
            if a["hex"] == self.selected:
                p.setPen(QPen(INK, 2))
                p.setBrush(Qt.NoBrush)
                p.drawEllipse(QPointF(0, 0), 19, 19)
            p.setPen(QPen(QColor(0, 0, 0, 220), 1.4))
            p.setBrush(altitude_color(a["alt"]))
            if a["heading"] is None:
                p.drawEllipse(QPointF(0, 0), 5, 5)     # direction not reported
            else:
                p.rotate(a["heading"])
                p.drawPolygon(self.ARROW)
            p.restore()

        # Labels: selected first, then airborne, then nearest; take the first spot that is free.
        font = self.sized(9)
        p.setFont(font)
        fm = QFontMetrics(font)
        taken = [QRectF(q.x() - 9 * k, q.y() - 9 * k, 18 * k, 18 * k) for _, q in shown]
        taken.append(self.legend_rect())
        if self.s["show_radar"]:
            taken.append(self.radar_legend_rect())
        if self.s["show_sources"] and self.sources:
            taken.append(self.sources_rect())
        home = self.to_screen(self.s["lat"], self.s["lon"])
        taken.append(QRectF(home.x() - 13, home.y() - 34, 26, 36))     # the location pin
        self.hidden_labels = 0
        for a, q in sorted(shown, key=lambda t: (t[0]["hex"] != self.selected,
                                                   t[0]["alt"] == "ground")):
            lines = self.label_lines(a)
            if not lines:
                break
            w = max(fm.horizontalAdvance(t) for t in lines) + 6
            h = fm.height() * len(lines) + 2
            far, dx, dy = 15 * k, 11 * k, 9 * k      # keep labels clear of the arrow
            for x, y in ((far, -h / 2), (-far - w, -h / 2), (-w / 2, far), (-w / 2, -far - h),
                         (dx, dy), (dx, -dy - h), (-dx - w, dy), (-dx - w, -dy - h)):
                r = QRectF(q.x() + x, q.y() + y, w, h)
                if view.contains(r) and not any(r.intersects(t) for t in taken):
                    break
            else:
                self.hidden_labels += 1
                continue
            taken.append(r)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(16, 21, 28, 190))
            p.drawRoundedRect(r, 3, 3)
            p.setPen(INK)
            for i, t in enumerate(lines):
                p.drawText(QPointF(r.x() + 3, r.y() + 1 + fm.ascent() + i * fm.height()), t)

    def legend_rect(self):
        return QRectF(12, 12, 108, 226)

    def draw_legend(self, p):
        r = self.legend_rect()
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(16, 21, 28, 225))
        p.drawRoundedRect(r, 6, 6)
        unit, k = UNITS[self.s["units"]][2:4]
        p.setFont(self.sized(9, True))
        p.setPen(INK)
        p.drawText(QPointF(r.x() + 10, r.y() + 20), f"Altitude ({unit})")
        bar = QRectF(r.x() + 12, r.y() + 36, 13, 150)
        top = ALT_STOPS[-1][0]
        grad = QLinearGradient(bar.bottomLeft(), bar.topLeft())
        for ft, c in ALT_STOPS:
            grad.setColorAt(ft / top, c)
        p.setPen(Qt.NoPen)
        p.setBrush(grad)
        p.drawRect(bar)
        p.setFont(self.sized(8.5))
        p.setPen(INK)
        for ft in (0, 10000, 20000, 30000, 40000):
            y = bar.bottom() - bar.height() * ft / top
            p.drawText(QPointF(bar.right() + 8, y + 4),
                       f"{round(ft * k, -2):,.0f}" + ("+" if ft == top else ""))
        p.setPen(Qt.NoPen)
        p.setBrush(GROUND)
        p.drawRect(QRectF(bar.x(), bar.bottom() + 14, 13, 11))
        p.setPen(INK)
        p.drawText(QPointF(bar.right() + 8, bar.bottom() + 24), "On ground")

    BAND_H = 9

    def radar_legend_rect(self):
        alt = self.legend_rect()
        h = 34 + self.BAND_H * len(RADAR_BANDS) + 10
        if alt.bottom() + 10 + h <= self.height() - 24:    # below the altitude key
            return QRectF(alt.x(), alt.bottom() + 10, alt.width(), h)
        return QRectF(alt.right() + 10, alt.y(), alt.width(), h)   # short window: beside it

    def draw_radar_legend(self, p):
        r = self.radar_legend_rect()
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(16, 21, 28, 225))
        p.drawRoundedRect(r, 6, 6)
        p.setFont(self.sized(9, True))
        p.setPen(INK)
        p.drawText(QPointF(r.x() + 10, r.y() + 20), "Weather radar")
        p.setFont(self.sized(8.5))
        x, bottom = r.x() + 12, r.y() + 34 + self.BAND_H * len(RADAR_BANDS)
        for i, (_, colour, label) in enumerate(RADAR_BANDS):     # heaviest at the top
            band = QRectF(x, bottom - (i + 1) * self.BAND_H, 13, self.BAND_H)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(colour))
            p.setOpacity(RADAR_OPACITY)    # as it looks on the map
            p.drawRect(band)
            p.setOpacity(1)
            if label:
                p.setPen(INK)
                p.drawText(QPointF(band.right() + 8, band.center().y() + 4), label)

    def sources_rect(self):
        name, text = QFontMetrics(self.sized(9, True)), QFontMetrics(self.sized(8.5))
        w = max([name.horizontalAdvance("Data sources")]
                + [14 + name.horizontalAdvance(n) for _, n, _ in self.sources]
                + [14 + text.horizontalAdvance(t) for _, _, t in self.sources]) + 20
        row = name.height() + text.height() + 5
        return QRectF(self.width() - w - 12, 12, w, name.height() + 14 + row * len(self.sources))

    def draw_sources(self, p):
        r = self.sources_rect()
        bold, normal = self.sized(9, True), self.sized(8.5)
        name, text = QFontMetrics(bold), QFontMetrics(normal)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(16, 21, 28, 225))
        p.drawRoundedRect(r, 6, 6)
        p.setFont(bold)
        p.setPen(INK)
        x, y = r.x() + 10, r.y() + 7
        p.drawText(QPointF(x, y + name.ascent()), "Data sources")
        y += name.height() + 4
        for state, server, status in self.sources:
            p.setPen(Qt.NoPen)
            p.setBrush(SOURCE_COLORS[state])
            p.drawEllipse(QPointF(x + 4, y + name.height() / 2), 4, 4)
            p.setFont(bold)
            p.setPen(INK)
            p.drawText(QPointF(x + 14, y + name.ascent()), server)
            p.setFont(normal)
            p.setPen(MUTED)
            p.drawText(QPointF(x + 14, y + name.height() + text.ascent()), status)
            y += name.height() + text.height() + 5

    def draw_details(self, p):
        a = next((a for a in self.aircraft if a["hex"] == self.selected), None)
        if not a:
            return
        dunit, per_nm, aunit, per_ft = UNITS[self.s["units"]][:4]
        compass = "N NE E SE S SW W NW".split()[round(a["bearing"] / 45) % 8]
        lines = [a["callsign"] or a["reg"] or a["hex"].upper(),
                 "Aircraft: " + (a["desc"] or a["type"] or "unknown"),
                 "Registration: " + (a["reg"] or "unknown"),
                 "Altitude: " + ("unknown" if a["alt"] is None else self.fmt_alt(a["alt"])),
                 "Speed: " + ("unknown" if a["speed"] is None else self.fmt_speed(a["speed"])),
                 "Heading: " + ("unknown" if a["heading"] is None else f"{a['heading']:.0f}°")]
        if a["rate"] is not None:
            lines.append(f"Vertical: {round(a['rate'] * per_ft):+,} {aunit}/min")
        lines.append(f"From you: {a['dist'] * per_nm:.1f} {dunit} {compass}")
        if a["squawk"]:
            lines.append("Squawk: " + a["squawk"])
        self.box(p, lines, QPointF(12, self.height() - 12), bottom=True)

    def box(self, p, lines, at, center=False, bottom=False):
        bold, normal = self.sized(10, True), self.sized(10)
        fonts = [bold] + [normal] * (len(lines) - 1)
        lh = QFontMetrics(bold).height() + 1
        w = max(QFontMetrics(f).horizontalAdvance(t) for f, t in zip(fonts, lines)) + 20
        h = lh * len(lines) + 14
        r = QRectF(at.x() - (w / 2 if center else 0), at.y() - (h if bottom else 0), w, h)
        p.setPen(QPen(QColor(210, 225, 240, 90), 1))
        p.setBrush(QColor(16, 21, 28, 235))
        p.drawRoundedRect(r, 6, 6)
        p.setPen(INK)
        for i, (f, t) in enumerate(zip(fonts, lines)):
            p.setFont(f)
            p.drawText(QPointF(r.x() + 10, r.y() + 5 + lh * (i + 0.8)), t)


# ---------- settings window ----------

class SearchEdit(QLineEdit):
    """Enter searches instead of closing the settings window."""
    submitted = pyqtSignal()

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key_Return, Qt.Key_Enter):
            self.submitted.emit()
        else:
            super().keyPressEvent(e)


class SettingsDialog(QDialog):
    def __init__(self, settings, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Settings")
        self.setMinimumWidth(480)
        self.net, self.reply = QNetworkAccessManager(self), None
        self.place = settings["place"]
        self.per_nm = 1.0

        self.search = SearchEdit()
        self.search.setPlaceholderText("Address, town, postcode, or 51.47, -0.45")
        self.search.submitted.connect(self.find)
        self.find_btn = QPushButton("Find")
        self.find_btn.setAutoDefault(False)
        self.find_btn.clicked.connect(self.find)
        row = QHBoxLayout()
        row.addWidget(self.search)
        row.addWidget(self.find_btn)
        self.note = QLabel(self.place)
        self.note.setTextFormat(Qt.PlainText)
        self.note.setWordWrap(True)
        self.results = QListWidget()
        self.results.setFixedHeight(130)
        self.results.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.results.hide()
        self.results.currentItemChanged.connect(self.pick)

        c = QLocale(QLocale.C)
        self.lat, self.lon = QDoubleSpinBox(), QDoubleSpinBox()
        for box, limit, key in ((self.lat, 85, "lat"), (self.lon, 180, "lon")):
            box.setLocale(c)
            box.setDecimals(5)
            box.setRange(-limit, limit)
            box.setValue(settings[key] or 0)
            box.valueChanged.connect(self.edited)
        self.radius = QDoubleSpinBox()
        self.radius.setLocale(c)
        self.radius.setDecimals(1)
        self.units = QComboBox()
        self.units.addItems(UNITS)
        self.units.setCurrentText(settings["units"])
        self.set_units(settings["radius_nm"])
        self.units.currentTextChanged.connect(lambda _: self.set_units(self.radius_nm()))
        self.arrow_size = QComboBox()
        self.arrow_size.addItems(ARROW_SIZES)
        self.arrow_size.setCurrentText(settings["arrow_size"])
        self.refresh = QSpinBox()
        self.refresh.setRange(2, 60)
        self.refresh.setSuffix(" seconds")
        self.refresh.setValue(settings["refresh_s"])
        self.show_map = QCheckBox("Show map background")
        self.show_map.setChecked(settings["show_map"])
        self.show_radar = QCheckBox("Show weather radar (continental US only)")
        self.show_radar.setChecked(settings["show_radar"])
        self.source = QComboBox()
        for key, text in DATA_SOURCES.items():
            self.source.addItem(text, key)
        self.source.setCurrentIndex(list(DATA_SOURCES).index(settings["data_source"]))
        self.receiver = QLineEdit(settings["receivers"])
        self.receiver.setPlaceholderText("piaware.local, adsbexchange.local, 192.168.1.72 …")
        self.receiver.setToolTip("One or more receiver addresses, separated by commas.\n"
                                 "Each is tried in turn; the first that answers is used.")
        self.test_btn = QPushButton("Test")
        self.test_btn.setAutoDefault(False)
        self.test_btn.clicked.connect(self.test_receiver)
        self.test_reply = None
        receiver_row = QHBoxLayout()
        receiver_row.addWidget(self.receiver)
        receiver_row.addWidget(self.test_btn)
        self.receiver_note = QLabel("")
        self.receiver_note.setTextFormat(Qt.PlainText)
        self.receiver_note.setWordWrap(True)
        self.source.currentIndexChanged.connect(self.source_changed)
        self.source_changed()
        self.checks = {}
        for key, text in (("show_callsign", "Callsign"), ("show_altitude", "Altitude"),
                          ("show_speed", "Speed")):
            self.checks[key] = QCheckBox(text)
            self.checks[key].setChecked(settings[key])
        checks = QHBoxLayout()
        for w in self.checks.values():
            checks.addWidget(w)
        checks.addStretch()

        form = QFormLayout()
        form.addRow("Find location", row)
        form.addRow("", self.note)
        form.addRow("", self.results)
        form.addRow("Latitude", self.lat)
        form.addRow("Longitude (west is negative)", self.lon)
        form.addRow("Viewing radius", self.radius)
        form.addRow("Units", self.units)
        form.addRow("Aircraft arrow size", self.arrow_size)
        form.addRow("Aircraft data", self.source)
        form.addRow("Receivers", receiver_row)
        form.addRow("", self.receiver_note)
        form.addRow("Update every", self.refresh)
        form.addRow("Show on labels", checks)
        form.addRow("", self.show_map)
        form.addRow("", self.show_radar)
        self.buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(self.buttons)
        self.update_save()

    def keyPressEvent(self, e):
        """Enter must not press Save: the window stays open until Save is clicked."""
        if e.key() in (Qt.Key_Return, Qt.Key_Enter):
            if self.find_btn.hasFocus():
                self.find()
        else:
            super().keyPressEvent(e)

    def radius_nm(self):
        return self.radius.value() / self.per_nm

    def set_units(self, nm):
        unit, self.per_nm = UNITS[self.units.currentText()][:2]
        self.radius.setRange(1, math.floor(MAX_RADIUS_NM * self.per_nm))
        self.radius.setSuffix(" " + unit)
        self.radius.setValue(nm * self.per_nm)

    def update_save(self):
        self.buttons.button(QDialogButtonBox.Save).setEnabled(
            bool(self.lat.value() or self.lon.value()))

    def edited(self):
        self.place = ""
        self.note.setText("")
        self.update_save()

    def set_location(self, lat, lon, place):
        self.lat.setValue(lat)
        self.lon.setValue(lon)
        self.place = place
        self.note.setText(place)
        self.update_save()

    def find(self):
        text = self.search.text().strip()
        m = re.fullmatch(r"(-?\d+(?:\.\d+)?)\s*[, ]\s*(-?\d+(?:\.\d+)?)", text)
        if m and abs(float(m[1])) <= 85 and abs(float(m[2])) <= 180:
            self.results.hide()
            self.set_location(float(m[1]), float(m[2]), "")
            return
        if not text or self.reply:
            return
        self.query = text
        self.find_btn.setEnabled(False)
        self.note.setText("Searching…")
        self.lookup("osm")

    def lookup(self, service):
        # Try OpenStreetMap first; fall back to the US Census Bureau geocoder,
        # which covers nearly every US street address.
        if service == "osm":
            url = QUrl("https://nominatim.openstreetmap.org/search")
            q = QUrlQuery()
            q.addQueryItem("format", "jsonv2")
            q.addQueryItem("limit", "5")
            q.addQueryItem("q", bytes(QUrl.toPercentEncoding(self.query)).decode())
        else:
            url = QUrl("https://geocoding.geo.census.gov/geocoder/locations/onelineaddress")
            q = QUrlQuery()
            q.addQueryItem("benchmark", "Public_AR_Current")
            q.addQueryItem("format", "json")
            q.addQueryItem("address", bytes(QUrl.toPercentEncoding(self.query)).decode())
        url.setQuery(q)
        self.service = service
        self.reply = self.net.get(request(url))
        self.reply.finished.connect(self.found)

    def found(self):
        reply, self.reply = self.reply, None
        reply.deleteLater()
        service = self.service
        hits, failed = [], False
        try:
            if reply.error() != QNetworkReply.NoError:
                raise ValueError(reply.errorString())
            data = json.loads(bytes(reply.readAll()))
            if service == "osm":
                hits = [(h["display_name"], float(h["lat"]), float(h["lon"])) for h in data]
            else:
                hits = [(h["matchedAddress"], float(h["coordinates"]["y"]),
                         float(h["coordinates"]["x"]))
                        for h in data["result"]["addressMatches"][:5]]
        except (ValueError, KeyError, TypeError):
            failed = True
        if not hits and service == "osm":
            self.note.setText("Searching US Census address data…")
            self.lookup("census")
            return
        self.find_btn.setEnabled(True)
        self.results.clear()
        self.results.hide()
        if not hits:
            self.note.setText("Search failed. Check your connection, or enter coordinates below."
                              if failed else
                              "No match found. Try a nearby town, or enter coordinates below.")
            return
        for name, lat, lon in hits:
            item = QListWidgetItem(name)
            item.setData(Qt.UserRole, (lat, lon))
            self.results.addItem(item)
        self.results.setVisible(len(hits) > 1)
        self.results.setCurrentRow(0)

    def pick(self, item, _=None):
        if item:
            self.set_location(*item.data(Qt.UserRole), item.text())

    def source_changed(self, _=None):
        on = self.source.currentData() == "receiver"
        self.receiver.setEnabled(on)
        self.test_btn.setEnabled(on and not self.test_reply)

    def test_receiver(self):
        if self.test_reply:
            return
        self.test_queue = receiver_sources(self.receiver.text())
        if not self.test_queue:
            self.receiver_note.setText("Enter your receiver addresses first.")
            return
        self.test_results, self.test_found = {}, {}
        self.test_btn.setEnabled(False)
        self.receiver_note.setText("Testing…")
        self.try_next_url()

    def try_next_url(self):
        # Skip further paths on a receiver that has already answered or can't be reached.
        while self.test_queue and self.test_queue[0][0] in self.test_found:
            self.test_queue.pop(0)
        if not self.test_queue:
            self.show_test_results()
            return
        name, url = self.test_queue.pop(0)
        self.test_reply = self.net.get(request(url, RECEIVER_TIMEOUT_MS))
        self.test_reply.setProperty("name", name)
        self.test_reply.finished.connect(self.tested)

    def tested(self):
        reply, self.test_reply = self.test_reply, None
        reply.deleteLater()
        name = reply.property("name")
        try:
            if reply.error() != QNetworkReply.NoError:
                if reply.error() in UNREACHABLE:
                    self.test_found[name] = False
                raise ValueError(reply.errorString())
            planes = json.loads(bytes(reply.readAll()))["aircraft"]
            with_pos = sum(1 for a in planes if "lat" in a)
            self.test_found[name] = True
            self.test_results[name] = f"OK, tracking {len(planes)} aircraft ({with_pos} with positions)"
        except (ValueError, KeyError, TypeError) as e:
            self.test_results.setdefault(name, f"not found ({e})")
        self.try_next_url()

    def show_test_results(self):
        lines = [f"{name[len('Receiver '):]}: {text}" for name, text in self.test_results.items()]
        self.receiver_note.setText("\n".join(lines))
        self.source_changed()

    def values(self):
        return {"lat": self.lat.value(), "lon": self.lon.value(), "place": self.place,
                "radius_nm": self.radius_nm(), "units": self.units.currentText(),
                "arrow_size": self.arrow_size.currentText(),
                "refresh_s": self.refresh.value(), "show_map": self.show_map.isChecked(),
                "show_radar": self.show_radar.isChecked(),
                "data_source": self.source.currentData(),
                "receivers": ", ".join(split_receivers(self.receiver.text()))
                             or DEFAULTS["receivers"],
                **{k: w.isChecked() for k, w in self.checks.items()}}

    def done(self, result):
        if self.test_reply:
            reply, self.test_reply = self.test_reply, None
            reply.finished.disconnect(self.tested)
            reply.abort()
            reply.deleteLater()
        if self.reply:
            reply, self.reply = self.reply, None
            reply.finished.disconnect(self.found)
            reply.abort()
            reply.deleteLater()
        super().done(result)


# ---------- main window ----------

class Window(QMainWindow):
    def __init__(self):
        super().__init__()
        self.s = load_settings()
        self.setWindowTitle(f"ADS-B Viewer v{VERSION}")
        self.resize(1000, 760)
        self.net = QNetworkAccessManager(self)
        self.net.finished.connect(self.fetched)
        self.reply = None             # online feed request
        self.feed = 0
        self.failures = 0
        self.rx_reply = None          # receiver request
        self.rx_index = 0
        self.rx_retry = 0.0
        self.online = None            # (time, name, aircraft) from the last good fetch
        self.rx = None
        self.last_ok = None
        self.last_feed = ""
        self.errors = {}              # server name -> why its latest request failed

        self.map = MapView(self.s)
        self.setCentralWidget(self.map)
        bar = QToolBar()
        bar.setMovable(False)
        bar.setContextMenuPolicy(Qt.PreventContextMenu)
        self.addToolBar(bar)
        bar.addAction("Settings", self.open_settings)
        bar.addSeparator()
        self.toggles = {}
        for key, text in (("show_callsign", "Callsign"), ("show_altitude", "Altitude"),
                          ("show_speed", "Speed")):
            box = QCheckBox(text)
            box.setChecked(self.s[key])
            box.toggled.connect(lambda on, k=key: self.toggle(k, on))
            bar.addWidget(box)
            self.toggles[key] = box
        bar.addSeparator()
        box = QCheckBox("Radar")
        box.setToolTip("Weather radar (continental US only)")
        box.setChecked(self.s["show_radar"])
        box.toggled.connect(lambda on: self.toggle("show_radar", on))
        bar.addWidget(box)
        self.toggles["show_radar"] = box
        box = QCheckBox("Sources")
        box.setToolTip("Show which servers the aircraft data is coming from")
        box.setChecked(self.s["show_sources"])
        box.toggled.connect(lambda on: self.toggle("show_sources", on))
        bar.addWidget(box)
        self.toggles["show_sources"] = box
        bar.addSeparator()
        bar.addAction("Zoom in", lambda: self.map.zoom(1.4))
        bar.addAction("Zoom out", lambda: self.map.zoom(1 / 1.4))
        bar.addAction("Reset view", self.map.fit)
        bar.addSeparator()
        self.full = bar.addAction("Full screen", self.toggle_full_screen)
        self.full.setShortcut(QKeySequence(Qt.Key_F11))
        self.full.setToolTip("Full screen (F11)")
        self.leave_full = QShortcut(QKeySequence(Qt.Key_Escape), self, self.toggle_full_screen)
        self.leave_full.setEnabled(False)

        self.status = QLabel()
        self.statusBar().addWidget(self.status, 1)
        self.poll = QTimer(self)
        self.poll.timeout.connect(self.fetch)
        self.clock = QTimer(self)
        self.clock.timeout.connect(self.tick)
        self.clock.start(1000)
        if self.map.located:
            self.restart()
        else:
            QTimer.singleShot(0, self.open_settings)

    def toggle_full_screen(self):
        # Flip only the full-screen bit, so a maximized window returns to maximized.
        self.setWindowState(self.windowState() ^ Qt.WindowFullScreen)

    def changeEvent(self, e):
        super().changeEvent(e)
        if e.type() == QEvent.WindowStateChange:
            self.full.setText("Exit full screen" if self.isFullScreen() else "Full screen")
            self.leave_full.setEnabled(self.isFullScreen())

    def toggle(self, key, on):
        self.s[key] = on
        self.save()
        self.map.update()

    def save(self):
        try:
            save_settings(self.s)
        except OSError as e:
            self.statusBar().showMessage(f"Could not save settings: {e}", 10000)

    def open_settings(self):
        d = SettingsDialog(self.s, self)
        accepted = d.exec_() == QDialog.Accepted
        d.deleteLater()
        if not accepted:
            return
        before = dict(self.s)
        self.s.update(d.values())
        self.save()
        for key, box in self.toggles.items():
            box.blockSignals(True)
            box.setChecked(self.s[key])
            box.blockSignals(False)
        if any(before[k] != self.s[k] for k in ("lat", "lon", "radius_nm")):
            self.map.aircraft = []
            self.map.fit()
            self.last_ok = None
            self.online = self.rx = None
        self.restart()
        self.map.update()

    def restart(self):
        for attr in ("reply", "rx_reply"):
            old = getattr(self, attr)
            if old:
                setattr(self, attr, None)
                old.abort()
        self.failures = 0
        self.feed = 0
        self.errors = {}
        self.rx_index = 0
        self.rx_retry = 0.0
        if self.s["data_source"] != "receiver":
            self.rx = None
        self.poll.start(self.s["refresh_s"] * 1000)
        self.fetch()

    def fetch(self):
        if not self.map.located:
            return
        self.fetch_online()
        self.fetch_receiver()

    def fetch_online(self):
        if self.reply:
            return
        url = FEEDS[self.feed][1]
        # The feed only gets a location rounded to about 1 km. The extra 1 nm
        # covers the rounding, and parse_aircraft applies the exact radius.
        url = url.format(lat=round(self.s["lat"], 2), lon=round(self.s["lon"], 2),
                         dist=min(250, math.ceil(self.s["radius_nm"]) + 1))
        self.reply = self.net.get(request(url))

    def fetch_receiver(self):
        if (self.rx_reply or self.s["data_source"] != "receiver"
                or time.monotonic() < self.rx_retry):
            return
        sources = receiver_sources(self.s["receivers"])
        if not sources:
            return
        self.rx_index %= len(sources)
        self.rx_reply = self.net.get(request(sources[self.rx_index][1], RECEIVER_TIMEOUT_MS))

    def read(self, reply):
        if reply.error() != QNetworkReply.NoError:
            raise ValueError(reply.errorString())
        return parse_aircraft(json.loads(bytes(reply.readAll())),
                              self.s["lat"], self.s["lon"], self.s["radius_nm"])

    def fetched(self, reply):
        reply.deleteLater()
        if reply is self.reply:
            self.reply = None
            self.online_done(reply)
        elif reply is self.rx_reply:
            self.rx_reply = None
            self.receiver_done(reply)
        # anything else was superseded by a settings change

    def online_done(self, reply):
        name = FEEDS[self.feed][0]
        try:
            planes = self.read(reply)
        except (ValueError, TypeError, AttributeError) as e:
            print(f"{name}: {e}", file=sys.stderr)
            self.errors[name] = failure_reason(reply)
            self.feed = (self.feed + 1) % len(FEEDS)
            self.failures += 1
            if self.failures < len(FEEDS):
                self.fetch_online()     # try the other feed straight away
            self.tick()
            return
        self.failures = 0
        self.errors.pop(name, None)
        self.online = (time.monotonic(), name, planes)
        self.combine()

    def receiver_done(self, reply):
        sources = receiver_sources(self.s["receivers"])
        if not sources:
            return
        name = sources[self.rx_index % len(sources)][0]
        try:
            planes = self.read(reply)
        except (ValueError, TypeError, AttributeError) as e:
            print(f"{name}: {e}", file=sys.stderr)
            self.errors[name] = failure_reason(reply)
            if reply.error() in UNREACHABLE:
                # Not on this network: skip that receiver's other paths.
                while self.rx_index + 1 < len(sources) and sources[self.rx_index + 1][0] == name:
                    self.rx_index += 1
            self.rx_index += 1
            if self.rx_index < len(sources):
                self.fetch_receiver()   # try the next address straight away
            else:
                self.rx_index = 0       # none answered: look again in a minute
                self.rx_retry = time.monotonic() + RECEIVER_RETRY_SECONDS
            self.tick()
            return
        self.errors.pop(name, None)
        self.rx = (time.monotonic(), name[len("Receiver "):], planes)
        self.combine()

    def combine(self):
        """Merge the online and receiver aircraft, keeping the freshest position of each."""
        now = time.monotonic()
        parts = [p for p in (self.online, self.rx) if p and now - p[0] <= STALE_SECONDS]
        merged = {}
        for _, _, planes in parts:
            for a in planes:
                old = merged.get(a["hex"])
                if old is None:
                    merged[a["hex"]] = a
                    continue
                new, other = (a, old) if a["age"] < old["age"] else (old, a)
                new = dict(new)
                for k in ("callsign", "reg", "type", "desc", "squawk"):
                    new[k] = new[k] or other[k]   # the online feeds know registration and type
                merged[a["hex"]] = new
        self.map.aircraft = sorted(merged.values(), key=lambda a: a["dist"])
        self.last_ok = max(p[0] for p in parts) if parts else self.last_ok
        names = [p[1] for p in parts]
        if self.rx in parts:
            n_rx = len(self.rx[2])
            names[-1] = f"receiver {self.rx[1]} ({n_rx} in range)"
        self.last_feed = " + ".join(names)
        self.map.update()
        self.tick()

    def source_rows(self):
        """(state, server, status) for every server the app uses or could use."""
        if not self.map.located:
            return []
        now = time.monotonic()

        def row(server, key, latest, standby):
            fresh = latest and latest[1] == server and now - latest[0] <= STALE_SECONDS
            age = int(now - latest[0]) if fresh else 0
            if key in self.errors:
                text = "Failed: " + self.errors[key]
                return "error", server, text + (f", last data {age} s ago" if fresh else "")
            if fresh:
                return "ok", server, f"In use, {len(latest[2])} aircraft, {age} s ago"
            return "standby", server, standby

        online_up = self.online and now - self.online[0] <= STALE_SECONDS
        rows = [row(name, name, self.online,
                    "Standby, not being queried" if online_up or i != self.feed else "Connecting…")
                for i, (name, _) in enumerate(FEEDS)]
        if self.s["data_source"] != "receiver":
            return rows + [("standby", "My receivers", "Off, turn on in Settings")]
        rx_up = self.rx and now - self.rx[0] <= STALE_SECONDS
        for name in dict.fromkeys(n for n, _ in receiver_sources(self.s["receivers"])):
            rows.append(row(name[len("Receiver "):], name, self.rx,
                            "Standby, not being queried" if rx_up else "Connecting…"))
        return rows

    def tick(self):
        rows = self.source_rows()
        if rows != self.map.sources:
            self.map.sources = rows
            if self.s["show_sources"]:
                self.map.update()
        failing = (self.failures >= len(FEEDS)
                   and not (self.rx and time.monotonic() - self.rx[0] <= STALE_SECONDS))
        if self.last_ok is None:
            self.map.message = "Can't reach the aircraft feeds. Retrying…" if failing else ""
            self.status.setText("Waiting for aircraft data…" if self.map.located else "No location set")
            self.map.update()
            return
        age = int(time.monotonic() - self.last_ok)
        if age > STALE_SECONDS and self.map.aircraft:
            self.map.aircraft = []
        message = ("No aircraft data for over a minute. Retrying…" if age > STALE_SECONDS else
                   f"Feeds not responding. Positions are {age} s old." if failing else "")
        if message != self.map.message:
            self.map.message = message
            self.map.update()
        n = len(self.map.aircraft)
        text = f"{n} aircraft in range  ·  {self.last_feed}, updated {age} s ago"
        if self.map.hidden_labels:
            text += f"  ·  {self.map.hidden_labels} labels hidden to avoid overlap, zoom in to see them"
        self.status.setText(text)


def airplane_icon():
    """White airliner on a blue rounded square, drawn at the sizes the desktop asks for."""
    def outline():
        # Top view, nose up, in a 100 x 100 box.
        body = QPainterPath()
        body.addRoundedRect(QRectF(44, 6, 12, 88), 6, 6)
        wings = QPainterPath()
        wings.addPolygon(QPolygonF([QPointF(46, 36), QPointF(54, 36), QPointF(95, 60),
                                    QPointF(95, 67), QPointF(54, 56), QPointF(46, 56),
                                    QPointF(5, 67), QPointF(5, 60)]))
        tail = QPainterPath()
        tail.addPolygon(QPolygonF([QPointF(47, 78), QPointF(53, 78), QPointF(70, 89),
                                   QPointF(70, 94), QPointF(53, 90), QPointF(47, 90),
                                   QPointF(30, 94), QPointF(30, 89)]))
        return body.united(wings).united(tail).simplified()
    plane = outline()
    icon = QIcon()
    for size in (16, 24, 32, 48, 64, 128, 256):
        pm = QPixmap(size, size)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing)
        p.scale(size / 100, size / 100)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#1f6fd1"))
        p.drawRoundedRect(QRectF(2, 2, 96, 96), 20, 20)
        p.translate(50, 50)
        p.rotate(45)                 # heading north-east
        p.scale(0.82, 0.82)
        p.translate(-50, -50)
        p.setBrush(QColor("white"))
        p.drawPath(plane)
        p.end()
        icon.addPixmap(pm)
    return icon


def main():
    if sys.platform == "win32":
        # Give the app its own taskbar entry, so Windows shows our icon rather than Python's.
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(f"{APP}.{VERSION}")
        except (AttributeError, OSError):
            pass
    if sys.platform == "win32":      # follow the Windows display scaling setting
        QApplication.setAttribute(Qt.AA_EnableHighDpiScaling)
        QApplication.setAttribute(Qt.AA_UseHighDpiPixmaps)
        QApplication.setHighDpiScaleFactorRoundingPolicy(
            Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    app = QApplication(sys.argv)
    app.setApplicationName("ADS-B Viewer")
    app.setApplicationVersion(VERSION)
    app.setDesktopFileName(APP)
    app.setWindowIcon(airplane_icon())
    w = Window()
    w.show()
    sys.exit(app.exec_())


if __name__ == "__main__":
    main()
