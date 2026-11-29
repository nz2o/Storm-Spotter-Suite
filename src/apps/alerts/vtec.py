"""P-VTEC parsing (NWS Directive 10-1703).

/O.CON.KMOB.SU.Y.0007.000000T0000Z-261130T0900Z/
 |  |   |    |  | |    |              `- event end   (000000T0000Z = not given)
 |  |   |    |  | |    `- event begin
 |  |   |    |  | `- event tracking number (ETN)
 |  |   |    |  `- significance (W warning, A watch, Y advisory, S statement, ...)
 |  |   |    `- phenomenon (TO, SV, FF, ...)
 |  |   `- issuing office (4 letters)
 |  `- action (NEW, CON, EXT, EXA, EXB, UPG, CAN, EXP, COR, ROU)
 `- product class (O operational, T test, E experimental, X experimental VTEC)
"""

import re
from dataclasses import dataclass
from datetime import UTC, datetime

_PVTEC = re.compile(
    r"/(?P<cls>[OTEX])\.(?P<action>[A-Z]{3})\.(?P<office>[A-Z]{4})\.(?P<phen>[A-Z]{2})"
    r"\.(?P<sig>[A-Z])\.(?P<etn>\d{4})\.(?P<begin>\d{6}T\d{4}Z)-(?P<end>\d{6}T\d{4}Z)/"
)

# Actions that end the event they name.
TERMINAL_ACTIONS = {"CAN", "EXP", "UPG"}


def _vtec_time(value):
    if value == "000000T0000Z":
        return None
    return datetime.strptime(value, "%y%m%dT%H%MZ").replace(tzinfo=UTC)


@dataclass(frozen=True)
class Vtec:
    product_class: str
    action: str
    office: str  # 4-letter, e.g. "KBMX"
    phenomenon: str
    significance: str
    etn: int
    begins: datetime | None
    ends: datetime | None

    @property
    def wfo(self):
        """3-letter office code as used by api.weather.gov offices, e.g. "BMX"."""
        return self.office[1:] if len(self.office) == 4 else self.office

    @property
    def is_terminal(self):
        return self.action in TERMINAL_ACTIONS

    def event_key(self, year):
        return f"{self.office}.{self.phenomenon}.{self.significance}.{self.etn:04d}.{year}"

    def iem_url(self, year):
        return (
            "https://mesonet.agron.iastate.edu/vtec/"
            f"?wfo={self.office}&phenomena={self.phenomenon}&significance={self.significance}"
            f"&eventid={self.etn:04d}&year={year}"
        )


def parse(value):
    match = _PVTEC.search(value or "")
    if not match:
        return None
    return Vtec(
        product_class=match["cls"],
        action=match["action"],
        office=match["office"],
        phenomenon=match["phen"],
        significance=match["sig"],
        etn=int(match["etn"]),
        begins=_vtec_time(match["begin"]),
        ends=_vtec_time(match["end"]),
    )


def parse_all(values):
    """Operational VTECs only; test/experimental strings are ignored."""
    parsed = (parse(v) for v in values or [])
    return [v for v in parsed if v is not None and v.product_class == "O"]


def primary(vtecs):
    """The event a CAP message is "about": the first non-terminal VTEC, else the first."""
    for v in vtecs:
        if not v.is_terminal:
            return v
    return vtecs[0] if vtecs else None
