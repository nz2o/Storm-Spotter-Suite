"""Decode NEXRAD Level III "digital radial data array" products (packet 16), such as
correlation coefficient (N0C, product 161), and draw them as a map image.

Only what the live map needs: radar position, scan time, the scale/offset that turns data
levels into values, and the radials. Format: NOAA ICD 2620001 (RPG to Class 1 User).
Files from the public NOAA Level III archive start with a WMO header, which is skipped.
"""

import bz2
import io
import math
import struct
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import numpy as np
from PIL import Image

MESSAGE_HEADER = 18
PRODUCT_DESCRIPTION = 102
RADIAL_PACKET = 16
GATE_M = {159: 250.0, 161: 250.0, 163: 250.0, 165: 250.0}
EARTH_RADIUS_M = 6371000.0


class Level3Error(Exception):
    pass


@dataclass
class RadialProduct:
    code: int
    lat: float
    lon: float
    scan_time: datetime
    elevation: float  # degrees
    scale: float
    offset: float
    leading_flags: int  # data levels below this are flags (no data / range folded)
    first_bin: int
    gate_m: float
    azimuths: np.ndarray  # start angle of each radial, degrees
    widths: np.ndarray  # degrees
    levels: np.ndarray  # (radials, bins) uint8 data levels

    def values(self):
        """Physical values, NaN where there's no data."""
        data = (self.levels.astype(np.float32) - self.offset) / self.scale
        data[self.levels < self.leading_flags] = np.nan
        return data


def _find_message(raw):
    """Skip a WMO/AWIPS header if present: the message starts at the product code."""
    for start in range(0, min(len(raw), 64)):
        code = struct.unpack(">h", raw[start : start + 2])[0]
        if 16 <= code <= 299 and raw[start + MESSAGE_HEADER : start + MESSAGE_HEADER + 2] == (
            b"\xff\xff"
        ):
            return start
    raise Level3Error("Not a Level III product")


def _date(days, seconds):
    return datetime(1970, 1, 1, tzinfo=UTC) + timedelta(days=days - 1, seconds=seconds)


def parse(raw):
    start = _find_message(raw)
    pdb = raw[start + MESSAGE_HEADER : start + MESSAGE_HEADER + PRODUCT_DESCRIPTION]
    if len(pdb) < PRODUCT_DESCRIPTION:
        raise Level3Error("Truncated product")
    halfwords = struct.unpack(">51h", pdb)  # 1-based halfword n of the PDB = halfwords[n - 10]

    def hw(n):
        return halfwords[n - 10]

    def u32(n):  # two halfwords, unsigned
        return struct.unpack(">I", pdb[(n - 10) * 2 : (n - 10) * 2 + 4])[0]

    def f32(n):
        return struct.unpack(">f", pdb[(n - 10) * 2 : (n - 10) * 2 + 4])[0]

    lat = struct.unpack(">i", pdb[2:6])[0] / 1000.0
    lon = struct.unpack(">i", pdb[6:10])[0] / 1000.0
    code = hw(16)
    scan_time = _date(hw(21), u32(22))
    elevation = hw(30) / 10.0
    scale, offset = f32(31), f32(33)
    leading_flags = hw(37)
    compressed = hw(51)
    symbology_offset = u32(55) * 2  # bytes from the start of the message header

    body = raw[start + MESSAGE_HEADER + PRODUCT_DESCRIPTION :]
    if compressed:
        try:
            body = bz2.decompress(body)
        except (OSError, ValueError) as exc:
            raise Level3Error(f"Bad compressed data: {exc}") from exc
    elif symbology_offset:
        body = raw[start + symbology_offset :]
    # Symbology block: divider, block id, length(4), layers, then layer divider + length(4).
    pos = 2 + 2 + 4 + 2 + 2 + 4
    packet = struct.unpack(">h", body[pos : pos + 2])[0]
    if packet != RADIAL_PACKET:
        raise Level3Error(f"Unsupported packet {packet}")
    _, first_bin, n_bins, _, _, _range_scale, n_radials = struct.unpack(">7h", body[pos : pos + 14])
    pos += 14
    levels = np.zeros((n_radials, n_bins), dtype=np.uint8)
    azimuths = np.zeros(n_radials, dtype=np.float32)
    widths = np.zeros(n_radials, dtype=np.float32)
    for i in range(n_radials):
        n_bytes, start_angle, delta = struct.unpack(">3h", body[pos : pos + 6])
        pos += 6
        row = np.frombuffer(body[pos : pos + min(n_bytes, n_bins)], dtype=np.uint8)
        levels[i, : len(row)] = row
        azimuths[i] = start_angle / 10.0
        widths[i] = delta / 10.0
        pos += n_bytes + (n_bytes % 2)
    # The dual-pol digital products (ZDR 159, CC 161, KDP 163, HC 165) use 0.25 km gates;
    # their packet's range-scale field (999) isn't a usable distance.
    gate_m = GATE_M.get(code, 1000.0)
    return RadialProduct(
        code=code,
        lat=lat,
        lon=lon,
        scan_time=scan_time,
        elevation=elevation,
        scale=scale,
        offset=offset,
        leading_flags=leading_flags,
        first_bin=first_bin,
        gate_m=gate_m,
        azimuths=azimuths,
        widths=widths,
        levels=levels,
    )


# --- drawing ----------------------------------------------------------------------------


def _mercator_y(lat):
    return math.log(math.tan(math.pi / 4 + math.radians(lat) / 2))


def bounds(product):
    """(south, west, north, east) of a box that holds the whole scan."""
    reach = product.gate_m * (product.first_bin + product.levels.shape[1])
    dlat = math.degrees(reach / EARTH_RADIUS_M)
    dlon = dlat / math.cos(math.radians(product.lat))
    return product.lat - dlat, product.lon - dlon, product.lat + dlat, product.lon + dlon


def tile_box(z, x, y):
    """(south, west, north, east) of a Web Mercator XYZ tile."""
    n = 2**z

    def lat(row):
        return math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * row / n))))

    return lat(y + 1), x / n * 360.0 - 180.0, lat(y), (x + 1) / n * 360.0 - 180.0


def render(product, colormap, size=1000, box=None, height=None, values=None, as_image=False):
    """PNG (bytes) of the scan in Web Mercator over `box` (south, west, north, east;
    default bounds(product), the whole scan), size x (height or size) pixels, transparent
    where there is no data. colormap(values) -> (N, 4) uint8 RGBA for an array of values.
    values: the (radials, gates) array to draw instead of product.values() (e.g. velocity
    made storm-relative). as_image: return the PIL image instead of PNG bytes. Pixel
    centres are sampled, so neighbouring tiles join without seams."""
    south, west, north, east = box or bounds(product)
    width, height = size, height or size
    step_x = (east - west) / width
    xs = west + step_x * (np.arange(width, dtype=np.float64) + 0.5)
    y_top, y_bottom = _mercator_y(north), _mercator_y(south)
    ys = y_top + (y_bottom - y_top) / height * (np.arange(height, dtype=np.float64) + 0.5)
    lats = np.degrees(2 * np.arctan(np.exp(ys)) - np.pi / 2)
    lon_grid, lat_grid = np.meshgrid(xs, lats)
    # Azimuth/range from the radar (equirectangular approximation: fine within 300 km).
    dx = np.radians(lon_grid - product.lon) * np.cos(np.radians(product.lat)) * EARTH_RADIUS_M
    dy = np.radians(lat_grid - product.lat) * EARTH_RADIUS_M
    rng = np.hypot(dx, dy)
    az = (np.degrees(np.arctan2(dx, dy)) + 360.0) % 360.0

    # Radial lookup: index of the radial covering each azimuth (radials are ~0.5 or 1 deg).
    order = np.argsort(product.azimuths)
    starts = product.azimuths[order]
    idx = np.searchsorted(starts, az, side="right") - 1
    idx[idx < 0] = len(starts) - 1  # before the first start: belongs to the last radial
    radial = order[idx]
    gate = (rng / product.gate_m).astype(np.int64) - product.first_bin
    n_bins = product.levels.shape[1]
    inside = (gate >= 0) & (gate < n_bins)
    data = product.values() if values is None else values
    values = np.full(az.shape, np.nan, dtype=np.float32)
    values[inside] = data[radial[inside], gate[inside]]

    rgba = np.zeros((height, width, 4), dtype=np.uint8)
    has = ~np.isnan(values)
    rgba[has] = colormap(values[has])
    image = Image.fromarray(rgba, "RGBA")
    if as_image:
        return image
    buffer = io.BytesIO()
    image.save(buffer, format="PNG", optimize=True)
    return buffer.getvalue()


# Correlation coefficient: the usual NWS-style scale. Low CC (< ~0.8) in a hook/couplet can
# mean lofted debris; 0.97+ is pure rain or snow.
CC_STOPS = [
    (0.20, (20, 0, 50)),
    (0.45, (0, 0, 140)),
    (0.60, (0, 0, 255)),
    (0.70, (0, 180, 255)),
    (0.75, (0, 255, 130)),
    (0.80, (130, 255, 0)),
    (0.85, (255, 255, 0)),
    (0.90, (255, 170, 0)),
    (0.93, (255, 80, 0)),
    (0.95, (230, 0, 0)),
    (0.97, (160, 0, 40)),
    (1.00, (230, 160, 230)),
    (1.05, (255, 230, 255)),
]


def cc_colormap(values):
    stops = np.array([s[0] for s in CC_STOPS])
    colors = np.array([s[1] for s in CC_STOPS], dtype=np.float32)
    out = np.empty((len(values), 4), dtype=np.uint8)
    v = np.clip(values, stops[0], stops[-1])
    for channel in range(3):
        out[:, channel] = np.interp(v, stops, colors[:, channel]).astype(np.uint8)
    out[:, 3] = 255
    return out


def cc_scale():
    """[value, css colour, label] stops for the map's colour bar."""
    labels = {0.2: "0.2", 0.6: "0.6", 0.8: "0.8", 0.9: "0.9", 1.0: "1.0"}
    return [
        [value, "#{:02x}{:02x}{:02x}".format(*color), labels.get(value, "")]
        for value, color in CC_STOPS
    ]


# --- other moments (Level II sweeps use these too) ----------------------------------------


def _interp(stops, values, transparent_below=None):
    points = np.array([s[0] for s in stops])
    colors = np.array([s[1] for s in stops], dtype=np.float32)
    out = np.empty((len(values), 4), dtype=np.uint8)
    v = np.clip(values, points[0], points[-1])
    for channel in range(3):
        out[:, channel] = np.interp(v, points, colors[:, channel]).astype(np.uint8)
    out[:, 3] = 255
    if transparent_below is not None:
        out[values < transparent_below, 3] = 0
    return out


def _bar(stops, labels):
    return [
        [value, "#{:02x}{:02x}{:02x}".format(*color), labels.get(value, "")]
        for value, color in stops
    ]


# Reflectivity, dBZ: the familiar NWS steps; under 5 dBZ (clear air, noise) is left out.
REF_STOPS = [
    (5, (4, 233, 231)), (10, (1, 159, 244)), (15, (3, 0, 244)), (20, (2, 253, 2)),
    (25, (1, 197, 1)), (30, (0, 142, 0)), (35, (253, 248, 2)), (40, (229, 188, 0)),
    (45, (253, 149, 0)), (50, (253, 0, 0)), (55, (212, 0, 0)), (60, (188, 0, 0)),
    (65, (248, 0, 253)), (70, (152, 84, 198)), (75, (253, 253, 253)),
]  # fmt: skip


def ref_colormap(values):
    points = np.array([s[0] for s in REF_STOPS])
    colors = np.array([s[1] for s in REF_STOPS], dtype=np.uint8)
    idx = np.clip(np.searchsorted(points, values, side="right") - 1, 0, len(points) - 1)
    out = np.empty((len(values), 4), dtype=np.uint8)
    out[:, :3] = colors[idx]
    out[:, 3] = np.where(values < points[0], 0, 255)
    return out


def ref_scale():
    return _bar(REF_STOPS, {5: "5", 20: "20", 35: "35", 50: "50", 65: "65 dBZ"})


# Radial velocity, knots (data are m/s): green toward the radar, red away.
KT = 1.943844
VEL_STOPS = [
    (-70, (255, 120, 255)), (-50, (0, 255, 120)), (-35, (0, 210, 0)), (-20, (0, 150, 0)),
    (-8, (40, 100, 40)), (-1, (90, 110, 90)), (0, (120, 120, 120)), (1, (110, 90, 90)),
    (8, (110, 40, 40)), (20, (160, 0, 0)), (35, (230, 0, 0)), (50, (255, 110, 70)),
    (70, (255, 230, 120)),
]  # fmt: skip


def vel_colormap(values):
    return _interp(VEL_STOPS, values * KT)


def vel_scale():
    return _bar(VEL_STOPS, {-50: "−50", -20: "−20", 0: "0", 20: "20", 50: "50 kt"})


# Differential reflectivity, dB.
ZDR_STOPS = [
    (-2, (60, 60, 60)), (-0.5, (150, 150, 150)), (0, (200, 200, 200)), (0.5, (0, 0, 200)),
    (1, (0, 160, 255)), (1.5, (0, 255, 150)), (2, (120, 255, 0)), (2.5, (255, 255, 0)),
    (3, (255, 170, 0)), (4, (255, 0, 0)), (5, (170, 0, 0)), (6, (255, 0, 255)),
    (8, (255, 255, 255)),
]  # fmt: skip


def zdr_colormap(values):
    return _interp(ZDR_STOPS, values)


def zdr_scale():
    return _bar(ZDR_STOPS, {-2: "−2", 0: "0", 2: "2", 4: "4", 6: "6", 8: "8 dB"})
