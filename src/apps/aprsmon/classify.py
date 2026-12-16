"""What kind of station sent a packet (FR-171): moving, fixed, weather, digipeater, igate,
object or other. From the symbol, the CWOP callsign pattern and the packet type; the
listener upgrades a station to "moving" once it's seen to move.
"""

from . import symbols

# What each kind keeps unless a site says otherwise (FR-171).
DEFAULT_STORE = {
    "moving": "full",
    "fixed": "latest",
    "weather": "latest",
    "digipeater": "latest",
    "igate": "latest",
    "object": "latest",
    "other": "latest",
}
STATION_KINDS = ("moving", "fixed", "weather", "digipeater", "igate", "object", "other")
LABELS = {
    "moving": "Moving stations (cars, handhelds, aircraft…)",
    "fixed": "Fixed stations (homes, base stations, EOCs…)",
    "weather": "Weather stations (incl. CWOP)",
    "digipeater": "Digipeaters",
    "igate": "iGates and gateways",
    "object": "Objects and items (repeaters, events, nets…)",
    "other": "Other",
}
PACKET_LABELS = {
    "position": "Positions",
    "mic_e": "Mic-E positions",
    "object": "Objects",
    "item": "Items",
    "status": "Status",
    "message": "Messages",
    "bulletin": "Bulletins",
    "weather": "Weather",
    "telemetry": "Telemetry",
    "nmea": "Raw GPS (NMEA)",
    "query": "Queries",
    "capabilities": "Capabilities",
    "third_party": "Third-party",
    "user_defined": "User-defined",
    "invalid": "Invalid / unreadable",
    "other": "Other",
}


def station_kind(packet):
    if packet.kind in ("object", "item"):
        return "object"
    if packet.weather or packet.kind == "weather" or symbols.CWOP.match(packet.source):
        return "weather"
    table, code = packet.symbol_table, packet.symbol_code
    if code == "#":
        return "digipeater"
    if code == "&" or (table == "/" and code == "I"):
        return "igate"
    which = "primary" if table == "/" else "alternate"
    if code and code in symbols.MOVING_CODES[which]:
        return "moving"
    if packet.speed_kt and packet.speed_kt >= 3:
        return "moving"
    if code and code in symbols.FIXED_CODES[which]:
        return "fixed"
    return "other"
