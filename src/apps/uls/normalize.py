"""USPS-style address normalization (Publication 28 abbreviations) and the address keys.

Its job is to make the same address typed two ways come out the same, so they share one
geocode ("123 North Main Street, Apt 4" and "123 N Main St Apt 4" are both
"123 N MAIN ST APT 4"). It isn't a full address parser and doesn't need to be: the result is
a cache key and the text sent to a geocoder, which copes with either spelling.

Deliberately dependency-free (no address-parsing library, no database extension), so it
works the same on any PostgreSQL or PostGIS version.
"""

import hashlib
import re
import uuid

# Street suffixes, Publication 28 Appendix C1: common spellings -> the standard abbreviation.
SUFFIXES = {
    "ALLEY": "ALY", "ALLEE": "ALY", "ALLY": "ALY", "ANNEX": "ANX", "ARCADE": "ARC",
    "AVENUE": "AVE", "AV": "AVE", "AVEN": "AVE", "AVENU": "AVE", "AVN": "AVE", "AVNUE": "AVE",
    "BAYOU": "BYU", "BEACH": "BCH", "BEND": "BND", "BLUFF": "BLF", "BOTTOM": "BTM",
    "BOULEVARD": "BLVD", "BOUL": "BLVD", "BOULV": "BLVD", "BRANCH": "BR", "BRIDGE": "BRG",
    "BROOK": "BRK", "BYPASS": "BYP", "CAMP": "CP", "CANYON": "CYN", "CAPE": "CPE",
    "CAUSEWAY": "CSWY", "CENTER": "CTR", "CENTRE": "CTR", "CIRCLE": "CIR", "CIRC": "CIR",
    "CIRCL": "CIR", "CLIFF": "CLF", "CLUB": "CLB", "COMMON": "CMN", "CORNER": "COR",
    "CORNERS": "CORS", "COURSE": "CRSE", "COURT": "CT", "COVE": "CV", "CREEK": "CRK",
    "CRESCENT": "CRES", "CREST": "CRST", "CROSSING": "XING", "CROSSROAD": "XRD",
    "CURVE": "CURV", "DALE": "DL", "DAM": "DM", "DIVIDE": "DV", "DRIVE": "DR", "DRIV": "DR",
    "DRV": "DR", "ESTATE": "EST", "ESTATES": "ESTS", "EXPRESSWAY": "EXPY", "EXPRESS": "EXPY",
    "EXTENSION": "EXT", "FALLS": "FLS", "FERRY": "FRY", "FIELD": "FLD", "FIELDS": "FLDS",
    "FLAT": "FLT", "FLATS": "FLTS", "FORD": "FRD", "FOREST": "FRST", "FORGE": "FRG",
    "FORK": "FRK", "FORKS": "FRKS", "FORT": "FT", "FREEWAY": "FWY", "GARDEN": "GDN",
    "GARDENS": "GDNS", "GATEWAY": "GTWY", "GLEN": "GLN", "GREEN": "GRN", "GROVE": "GRV",
    "HARBOR": "HBR", "HAVEN": "HVN", "HEIGHTS": "HTS", "HIGHWAY": "HWY", "HIGHWY": "HWY",
    "HIWAY": "HWY", "HIWY": "HWY", "HILL": "HL", "HILLS": "HLS", "HOLLOW": "HOLW",
    "ISLAND": "IS", "JUNCTION": "JCT", "KNOLL": "KNL", "LAKE": "LK", "LAKES": "LKS",
    "LANDING": "LNDG", "LANE": "LN", "LIGHT": "LGT", "LOOP": "LOOP", "MANOR": "MNR",
    "MEADOW": "MDW", "MEADOWS": "MDWS", "MILL": "ML", "MILLS": "MLS", "MISSION": "MSN",
    "MOUNT": "MT", "MOUNTAIN": "MTN", "ORCHARD": "ORCH", "PARKWAY": "PKWY", "PARKWY": "PKWY",
    "PKWAY": "PKWY", "PKY": "PKWY", "PASSAGE": "PSGE", "PIKE": "PIKE", "PINE": "PNE",
    "PINES": "PNES", "PLACE": "PL", "PLAIN": "PLN", "PLAINS": "PLNS", "PLAZA": "PLZ",
    "POINT": "PT", "POINTS": "PTS", "PORT": "PRT", "PRAIRIE": "PR", "RANCH": "RNCH",
    "RIDGE": "RDG", "RIVER": "RIV", "ROAD": "RD", "ROUTE": "RTE", "SHOAL": "SHL",
    "SHORE": "SHR", "SHORES": "SHRS", "SKYWAY": "SKWY", "SPRING": "SPG", "SPRINGS": "SPGS",
    "SQUARE": "SQ", "STATION": "STA", "STREET": "ST", "STR": "ST", "STRT": "ST",
    "SUMMIT": "SMT", "TERRACE": "TER", "TERR": "TER", "TRACE": "TRCE", "TRACK": "TRAK",
    "TRAIL": "TRL", "TRAILS": "TRL", "TRAILER": "TRLR", "TUNNEL": "TUNL",
    "TURNPIKE": "TPKE", "UNION": "UN", "VALLEY": "VLY", "VIADUCT": "VIA", "VIEW": "VW",
    "VILLAGE": "VLG", "VILLE": "VL", "VISTA": "VIS", "WALK": "WALK", "WELL": "WL",
    "WELLS": "WLS",
}  # fmt: skip
DIRECTIONS = {
    "NORTH": "N", "SOUTH": "S", "EAST": "E", "WEST": "W", "NORTHEAST": "NE",
    "NORTHWEST": "NW", "SOUTHEAST": "SE", "SOUTHWEST": "SW",
}  # fmt: skip
UNITS = {
    "APARTMENT": "APT", "SUITE": "STE", "BUILDING": "BLDG", "FLOOR": "FL", "ROOM": "RM",
    "DEPARTMENT": "DEPT", "SPACE": "SPC", "TRAILER": "TRLR", "BASEMENT": "BSMT",
}  # fmt: skip
_PUNCT = re.compile(r"[^A-Z0-9#/\- ]+")
_SPACES = re.compile(r"\s+")


def _words(text):
    text = (text or "").upper().replace("#", " # ")
    text = _PUNCT.sub(" ", text.replace(".", "").replace(",", " "))
    return _SPACES.sub(" ", text).strip().split(" ") if text.strip() else []


def street_line(text):
    words = _words(text)
    joined = " ".join(words)
    for long, short in (
        ("POST OFFICE BOX", "PO BOX"),
        ("P O BOX", "PO BOX"),
        ("RURAL ROUTE", "RR"),
        ("COUNTY ROAD", "CO RD"),
        ("STATE ROUTE", "SR"),
    ):
        joined = re.sub(rf"\b{long}\b", short, joined)
    out = []
    for w in joined.split(" ") if joined else []:
        w = DIRECTIONS.get(w, w)
        w = SUFFIXES.get(w, w)
        w = UNITS.get(w, w)
        out.append(w)
    return " ".join(out)


# A post office box, however it's written ("PO Box 12", "P.O. Box 12", "P O Box 12",
# "P. O. Box 12", "Post Office Box 12", "POBox 12", "POB 12", "Box 12"), after street_line()
# has turned the spaced and dotted forms into "PO BOX". Rural route boxes ("RR 2 Box 10")
# and private mailboxes ("PMB 5") aren't PO boxes.
_PO_BOX = re.compile(r"(^|\s)(PO ?BOX|POB)(\s|#|\d|$)|^BOX\s*#?\s*\d")


def is_po_box(street):
    return bool(_PO_BOX.search(street_line(street)))


def _street_sql(p):
    """street_line() in SQL, near enough for the PO box test: upper case, dots and commas
    gone, other punctuation as spaces, "#" spaced, spaces collapsed."""
    text = f"upper(coalesce({p}street, ''))"
    text = f"regexp_replace({text}, '[.,]', '', 'g')"
    text = f"regexp_replace({text}, '[^A-Z0-9#/ -]+', ' ', 'g')"
    text = f"regexp_replace({text}, '#', ' # ', 'g')"
    return f"btrim(regexp_replace({text}, '\\s+', ' ', 'g'))"


# The licence's PO box flag (owner request 2026-12-17: PO boxes never count inside a warning
# polygon, whatever fix is applied), from the FCC record alone: the PO box field with no
# street, or a street line that is a PO box however it's written. Same answer as is_po_box().
PO_BOX_SQL = (
    "((btrim(coalesce({p}street, '')) = '' AND btrim(coalesce({p}po_box, '')) <> '') OR "
    + "{s} ~ '(^| )(P ?O ?BOX|POB|POST OFFICE BOX)( |#|[0-9]|$)' OR "
    + "{s} ~ '^BOX ?#? ?[0-9]')"
)


def po_box_sql(p=""):
    return PO_BOX_SQL.format(p=p, s=_street_sql(p))


def zip5(text):
    digits = re.sub(r"\D", "", text or "")
    return digits[:5] if len(digits) >= 5 else ""


def city_name(text):
    return " ".join(_words(text))


def normalized(street, city, state, zip_code):
    """ "123 N MAIN ST APT 4, ANYTOWN, TN 37201"."""
    parts = [street_line(street), city_name(city)]
    last = " ".join(p for p in ((state or "").strip().upper(), zip5(zip_code)) if p)
    return ", ".join(p for p in (*parts, last) if p)


def key(text):
    """A 16-byte MD5 key, as a UUID (the database stores it in a uuid column)."""
    return uuid.UUID(hashlib.md5(text.encode("utf-8"), usedforsecurity=False).hexdigest())


def raw_text(street, po_box, city, state, zip_code):
    """The address as filed, for raw_key: the same text the load SQL hashes (RAW_KEY_SQL)."""
    zip_text = (zip_code or "").strip(" ")[:5]
    return "|".join((v or "").strip(" ").upper() for v in (street, po_box, city, state, zip_text))


def raw_key(street, po_box, city, state, zip_code):
    return key(raw_text(street, po_box, city, state, zip_code))


# The same as raw_key(), in SQL, over a row with these column names (used by the loader).
RAW_KEY_SQL = (
    "md5(upper(btrim({p}street, ' ')) || '|' || upper(btrim({p}po_box, ' ')) || '|' || "
    "upper(btrim({p}city, ' ')) || '|' || upper(btrim({p}state, ' ')) || '|' || "
    "upper(left(btrim({p}zip_code, ' '), 5)))::uuid"
)
