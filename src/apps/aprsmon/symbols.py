"""Lookup tables: APRS symbols (APRS 1.0.1 and the symbols addendum), Mic-E device codes and
"tocall" (destination) software codes. Facts from the specifications, written out here; no
third-party data files. Unknown codes fall back to a plain description.
"""

import re

# Primary table ("/"). Only the ones people meet day to day; the rest fall back to "Symbol x".
PRIMARY = {
    "!": "Police station",
    "#": "Digipeater",
    "$": "Phone",
    "%": "DX cluster",
    "&": "HF gateway",
    "'": "Small aircraft",
    "(": "Mobile satellite station",
    "*": "Snowmobile",
    "+": "Red Cross",
    ",": "Boy Scouts",
    "-": "House",
    ".": "X",
    "/": "Dot",
    ";": "Campground / portable",
    "<": "Motorcycle",
    "=": "Railroad engine",
    ">": "Car",
    "?": "File server",
    "@": "Hurricane / tropical storm",
    "A": "Aid station",
    "B": "BBS",
    "C": "Canoe",
    "E": "Eyeball (event)",
    "F": "Farm vehicle",
    "G": "Grid square",
    "H": "Hotel",
    "I": "TCP/IP station",
    "K": "School",
    "L": "PC user",
    "N": "NTS station",
    "O": "Balloon",
    "P": "Police",
    "R": "Recreational vehicle",
    "S": "Space shuttle",
    "T": "SSTV",
    "U": "Bus",
    "V": "ATV",
    "W": "National Weather Service site",
    "X": "Helicopter",
    "Y": "Yacht (sail)",
    "Z": "Windows station",
    "[": "Human / jogger",
    "\\": "Triangle (DF station)",
    "]": "Mailbox",
    "^": "Large aircraft",
    "_": "Weather station",
    "`": "Dish antenna",
    "a": "Ambulance",
    "b": "Bicycle",
    "c": "Incident command post",
    "d": "Fire department",
    "e": "Horse",
    "f": "Fire truck",
    "g": "Glider",
    "h": "Hospital",
    "i": "Island",
    "j": "Jeep",
    "k": "Truck",
    "l": "Laptop",
    "m": "Mic-E repeater",
    "n": "Node",
    "o": "Emergency operations centre",
    "p": "Rover (dog)",
    "q": "Grid square antenna",
    "r": "Repeater",
    "s": "Ship (power boat)",
    "t": "Truck stop",
    "u": "Truck (18-wheeler)",
    "v": "Van",
    "w": "Water station",
    "x": "X-APRS (Unix)",
    "y": "Yagi at QTH",
}
# Alternate table ("\\", or an overlay character 0-9 A-Z).
ALTERNATE = {
    "!": "Emergency",
    "#": "Digipeater",
    "&": "Gateway",
    "'": "Aircraft crash site",
    "(": "Cloudy",
    "*": "Snow",
    "-": "House",
    ">": "Car",
    "@": "Hurricane / tropical storm",
    "A": "Box",
    "B": "Blowing snow",
    "D": "Drizzle",
    "E": "Smoke",
    "F": "Freezing rain",
    "G": "Snow shower",
    "H": "Haze",
    "I": "Rain shower",
    "J": "Lightning",
    "K": "Kenwood radio",
    "L": "Lighthouse",
    "N": "Navigation buoy",
    "O": "Rocket",
    "P": "Parking",
    "Q": "Earthquake",
    "R": "Restaurant",
    "S": "Satellite",
    "T": "Thunderstorm",
    "U": "Sunny",
    "V": "VORTAC",
    "W": "NWS site",
    "X": "Pharmacy",
    "[": "Wall cloud",
    "^": "Aircraft",
    "_": "Weather station",
    "`": "Rain",
    "a": "ARRL / ARES / WinLink",
    "b": "Blowing dust / sand",
    "c": "Civil defence (RACES)",
    "d": "DX spot",
    "e": "Sleet",
    "f": "Funnel cloud",
    "g": "Gale flags",
    "h": "Ham store",
    "i": "Point of interest",
    "j": "Work zone",
    "k": "SUV",
    "m": "Value sign",
    "n": "Triangle",
    "o": "Small circle",
    "p": "Partly cloudy",
    "r": "Restrooms",
    "s": "Ship / boat",
    "t": "Tornado",
    "u": "Truck",
    "v": "Van",
    "w": "Flooding",
    "y": "Skywarn",
    "z": "Shelter",
}

# Station kinds by symbol code (either table unless noted).
MOVING_CODES = {
    "primary": set("'*<=>COPRSUXYabefgjkpsuv[^"),
    "alternate": set(">^ksuv"),
}
FIXED_CODES = {
    "primary": set("!+-;AHKWchoqrty`dBN"),
    "alternate": set("-Wacyhz"),
}


def describe(table, code):
    if not table or not code:
        return ""
    if table == "/":
        return PRIMARY.get(code, f"Symbol /{code}")
    name = ALTERNATE.get(code, f"Symbol \\{code}")
    if table not in "\\/":
        name = f"{name} ({table})"  # overlay character
    return name


def is_primary(table):
    return table == "/"


# Mic-E device codes (APRS Mic-E type codes): (prefix, suffix) of the status text.
MICE_KENWOOD = {  # prefix character, then the last character of the comment
    (">", "="): "Kenwood TH-D72",
    (">", "^"): "Kenwood TH-D74",
    (">", "&"): "Kenwood TH-D75",
    (">", ""): "Kenwood TH-D7A",
    ("]", "="): "Kenwood TM-D710",
    ("]", ""): "Kenwood TM-D700",
}
MICE_SUFFIX = {  # two-character suffix after a ` or ' prefix
    "_ ": "Yaesu VX-8",
    '_"': "Yaesu FTM-350",
    "_#": "Yaesu VX-8G",
    "_$": "Yaesu FT1D",
    "_%": "Yaesu FTM-400DR",
    "_)": "Yaesu FTM-100D",
    "_(": "Yaesu FT2D",
    "_0": "Yaesu FT3D",
    "_1": "Yaesu FTM-300D",
    "_3": "Yaesu FT5D",
    " X": "SainSonic AP510",
    "(5": "Anytone D578UV",
    "(8": "Anytone D878UV",
    "|3": "Byonics TinyTrak3",
    "|4": "Byonics TinyTrak4",
    ":4": "SCS P4dragon DR-7400",
    ":8": "SCS P4dragon DR-7800",
}

# Destination ("tocall") software codes, longest prefix first.
TOCALLS = [
    ("APK003", "Kenwood TH-D72"),
    ("APK004", "Kenwood TH-D74"),
    ("APK005", "Kenwood TH-D75"),
    ("APK102", "Kenwood TM-D710"),
    ("APK0", "Kenwood TH-D7"),
    ("APK1", "Kenwood TM-D700"),
    ("APY008", "Yaesu VX-8"),
    ("APY01D", "Yaesu FT1D"),
    ("APY02D", "Yaesu FT2D"),
    ("APY03D", "Yaesu FT3D"),
    ("APY05D", "Yaesu FT5D"),
    ("APY100", "Yaesu FTM-100D"),
    ("APY300", "Yaesu FTM-300D"),
    ("APY400", "Yaesu FTM-400DR"),
    ("APY", "Yaesu"),
    ("APAT", "Anytone"),
    ("APDR", "APRSdroid"),
    ("APDW", "Dire Wolf"),
    ("APX", "Xastir"),
    ("APU2", "UI-View"),
    ("APWW", "APRSIS32"),
    ("APRX", "aprx"),
    ("APLRG", "LoRa APRS iGate"),
    ("APLRT", "LoRa APRS tracker"),
    ("APLC", "APRScube"),
    ("APOT", "Argent OpenTracker"),
    ("APTT", "Byonics TinyTrak"),
    ("APBPQ", "BPQ32"),
    ("APJI", "jAPRSIgate"),
    ("APMI", "SQ5EKU iGate"),
    ("APN3", "Kantronics KPC-3"),
    ("APNU", "UIdigi"),
    ("APNX", "TNC-X"),
    ("APGO", "APRS-Go"),
    ("APPT", "KetaiTracker"),
    ("APAND", "APRSdroid"),
    ("APOSB", "OpenSPOT"),
    ("APMG", "PiCrumbs / MicroGate"),
    ("APZ", "Experimental"),
]


def tocall_device(dest):
    dest = (dest or "").split("-")[0].upper()
    for prefix, name in TOCALLS:
        if dest.startswith(prefix):
            return name
    return ""


CWOP = re.compile(r"^[C-G]W\d{3,5}$")
