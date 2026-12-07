"""Decode NEXRAD Level II (Archive II) data down to one sweep of one moment, for the live
map's radar.

Level II is the radar's full-resolution base data: every tilt, 0.25 km gates, 0.5° radials,
all moments (reflectivity REF, velocity VEL, spectrum width SW, differential reflectivity
ZDR, correlation coefficient RHO, differential phase PHI). NOAA publishes it on AWS twice:

- real-time "chunks" (unidata-nexrad-level2-chunks): each volume scan arrives as a start
  chunk and a run of pieces seconds after the radar sends them, so the lowest tilt is
  complete about a minute after the volume starts;
- complete volume files (unidata-nexrad-level2), a few minutes after the volume ends.

Both are a 24-byte volume header (start chunk / file only) followed by LDM records: a
4-byte big-endian size and a bzip2 block. Inside: messages, each behind a 12-byte CTM
header. Message 31 is one radial with its moments; everything else is metadata in fixed
2432-byte frames. Format: NOAA ICD 2620010 (RDA/RPG), the "Message Type 31" layout.

A sweep comes out as level3.RadialProduct, so level3.render draws it.
"""

import bz2
import struct
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import numpy as np

from .level3 import RadialProduct

CTM = 12
HEADER = 16
FRAME = 2432
VOLUME_HEADER = 24
MOMENTS = ("REF", "VEL", "SW ", "ZDR", "PHI", "RHO", "CFP")
END_OF_ELEVATION = (2, 4)  # radial status: end of elevation / end of volume


class Level2Error(Exception):
    pass


@dataclass
class _Cut:
    elevation_number: int
    angle: float = 0.0
    first_time: datetime | None = None
    azimuths: list = field(default_factory=list)
    widths: list = field(default_factory=list)
    rows: list = field(default_factory=list)
    gates: tuple | None = None  # (first gate m, gate interval m, scale, offset)
    complete: bool = False


def records(raw):
    """Decompressed LDM records of a Level II file or chunk."""
    pos = VOLUME_HEADER if raw[:4] == b"AR2V" else 0
    out = []
    while pos + 4 <= len(raw):
        size = abs(struct.unpack(">i", raw[pos : pos + 4])[0])
        pos += 4
        if size == 0 or pos + size > len(raw):
            break
        block = raw[pos : pos + size]
        pos += size
        try:
            out.append(bz2.decompress(block))
        except (OSError, ValueError) as exc:
            raise Level2Error(f"Bad compressed record: {exc}") from exc
    return out


def vcp_of(raw):
    """The volume coverage pattern (the radar's scan mode, e.g. 212) from the metadata
    (Message 5) in a volume's start chunk or file, or None."""
    for record in records(raw):
        pos = 0
        while pos + CTM + HEADER <= len(record):
            size_hw, _channel, msg_type = struct.unpack(">HBB", record[pos + CTM : pos + CTM + 4])
            if msg_type == 5:
                body = record[pos + CTM + HEADER : pos + CTM + HEADER + 6]
                return struct.unpack(">H", body[4:6])[0] if len(body) == 6 else None
            pos += CTM + size_hw * 2 if msg_type == 31 else FRAME
    return None


def _date(days, ms):
    return datetime(1970, 1, 1, tzinfo=UTC) + timedelta(days=days - 1, milliseconds=ms)


class SweepReader:
    """Feed it records in order; it keeps the radials of one moment per elevation cut.
    Moments are 8-bit except ZDR and PHI (16-bit in current RDA builds)."""

    def __init__(self, moment):
        if moment not in MOMENTS:
            raise Level2Error(f"Unknown moment {moment}")
        self.moment = moment.encode()
        self.cuts = {}
        self.lat = self.lon = None

    def feed(self, record):
        pos = 0
        while pos + CTM + HEADER <= len(record):
            size_hw, _channel, msg_type = struct.unpack(">HBB", record[pos + CTM : pos + CTM + 4])
            if msg_type == 31:
                body = record[pos + CTM + HEADER : pos + CTM + size_hw * 2]
                self._radial(body)
                pos += CTM + size_hw * 2
            elif msg_type == 0 and size_hw == 0:
                pos += FRAME  # padding
            else:
                pos += FRAME

    def _radial(self, body):
        if len(body) < 32:
            return
        ms, days, _az_num = struct.unpack(">IHH", body[4:12])
        azimuth = struct.unpack(">f", body[12:16])[0]
        spacing, status, elev_num = struct.unpack(">BBB", body[20:23])
        angle = struct.unpack(">f", body[24:28])[0]
        count = struct.unpack(">H", body[30:32])[0]
        pointers = struct.unpack(f">{count}I", body[32 : 32 + 4 * count])
        cut = self.cuts.get(elev_num)
        if cut is None:
            cut = self.cuts[elev_num] = _Cut(elev_num, angle)
        for ptr in pointers:
            kind, name = body[ptr : ptr + 1], body[ptr + 1 : ptr + 4]
            if kind == b"R" and name == b"VOL" and self.lat is None:
                self.lat, self.lon = struct.unpack(">ff", body[ptr + 8 : ptr + 16])
            elif kind == b"D" and name == self.moment:
                n, first, step = struct.unpack(">HHH", body[ptr + 8 : ptr + 14])
                word = body[ptr + 19]
                scale, offset = struct.unpack(">ff", body[ptr + 20 : ptr + 28])
                if word not in (8, 16) or scale == 0:
                    continue
                if cut.gates is None:
                    cut.gates = (first, step, scale, offset)
                    cut.first_time = _date(days, ms)
                dtype = np.uint8 if word == 8 else np.dtype(">u2")
                raw = body[ptr + 28 : ptr + 28 + n * (word // 8)]
                cut.rows.append(np.frombuffer(raw, dtype=dtype).astype(np.uint16))
                width = 0.5 if spacing == 1 else 1.0
                cut.azimuths.append((azimuth - width / 2) % 360.0)
                cut.widths.append(width)
        if status in END_OF_ELEVATION:
            cut.complete = True

    def lowest(self, min_radials=300):
        """The lowest complete cut that has the moment, as a RadialProduct, or None."""
        for number in sorted(self.cuts):
            cut = self.cuts[number]
            if cut.complete and cut.gates and len(cut.rows) >= min_radials:
                return _product(cut, self.lat, self.lon)
        return None

    def waiting(self):
        """True while the lowest cut with this moment may still be coming in."""
        return not any(c.complete and c.gates for c in self.cuts.values())


def _product(cut, lat, lon):
    first, step, scale, offset = cut.gates
    n = max(len(r) for r in cut.rows)
    wide = any(int(r.max(initial=0)) > 255 for r in cut.rows)
    levels = np.zeros((len(cut.rows), n), dtype=np.uint16 if wide else np.uint8)
    for i, row in enumerate(cut.rows):
        levels[i, : len(row)] = row
    return RadialProduct(
        code=0,
        lat=lat,
        lon=lon,
        scan_time=cut.first_time,
        elevation=round(cut.angle, 1),
        scale=scale,
        offset=offset,
        leading_flags=2,  # 0 = below threshold, 1 = range folded
        first_bin=round((first - step / 2) / step),
        gate_m=float(step),
        azimuths=np.array(cut.azimuths, dtype=np.float32),
        widths=np.array(cut.widths, dtype=np.float32),
        levels=levels,
    )


def lowest_sweep(chunks, moment):
    """RadialProduct of the lowest tilt with `moment` from an iterable of raw chunks (or one
    whole volume file), reading no further than needed; None if it isn't complete."""
    reader = SweepReader(moment)
    for raw in chunks:
        for record in records(raw):
            reader.feed(record)
        sweep = reader.lowest()
        if sweep is not None:
            return sweep
    return None


# --- caching a decoded sweep -------------------------------------------------------------


def dumps(product):
    import io

    buffer = io.BytesIO()
    np.savez_compressed(
        buffer,
        meta=np.array(
            [product.lat, product.lon, product.scan_time.timestamp(), product.elevation,
             product.scale, product.offset, product.leading_flags, product.first_bin,
             product.gate_m],
            dtype=np.float64,
        ),
        azimuths=product.azimuths, widths=product.widths, levels=product.levels,
    )  # fmt: skip
    return buffer.getvalue()


def loads(blob):
    import io

    data = np.load(io.BytesIO(blob))
    lat, lon, ts, elev, scale, offset, flags, first_bin, gate_m = data["meta"].tolist()
    return RadialProduct(
        code=0, lat=lat, lon=lon, scan_time=datetime.fromtimestamp(ts, UTC), elevation=elev,
        scale=scale, offset=offset, leading_flags=int(flags), first_bin=int(first_bin),
        gate_m=gate_m, azimuths=data["azimuths"], widths=data["widths"], levels=data["levels"],
    )  # fmt: skip
