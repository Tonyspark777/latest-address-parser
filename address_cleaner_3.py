import re
import io
import json
import os
from pathlib import Path
import pandas as pd
import streamlit as st

st.set_page_config(page_title="UK Address Cleaner", layout="wide")

# Optional logo
try:
    st.image("RAND Main Logo (1).png", width=150)
except Exception:
    pass

st.title("Address Parsing Tool")
st.write(
    "Upload any CSV/Excel containing messy address strings and get clean fields: "
    "**building_number, address line 1–4, town_or_city, postcode, block, confidence**."
)

# =========================================================
# Rules storage (user-defined corrections persist to disk)
# =========================================================
RULES_FILE = Path("address_rules.json")


def load_rules() -> dict:
    if RULES_FILE.exists():
        try:
            return json.loads(RULES_FILE.read_text())
        except Exception:
            return {}
    return {}


def save_rules(rules: dict) -> None:
    try:
        RULES_FILE.write_text(json.dumps(rules, indent=2))
    except Exception as e:
        st.warning(f"Could not save rules: {e}")


if "rules" not in st.session_state:
    st.session_state.rules = load_rules()


def rule_key(s: str) -> str:
    """Normalise an address string into a stable key for rule lookup."""
    return re.sub(r"\s+", " ", (s or "").strip().upper())


# =========================================================
# Parsing utilities
# =========================================================
POSTCODE_RE = re.compile(r"\b[A-Z]{1,2}\d{1,2}[A-Z]?\s?\d[A-Z]{2}\b", re.I)

# ---- Comprehensive UK street types ----
# Source: Royal Mail / OS address conventions, common UK thoroughfare suffixes.
STREET_TYPES_LIST = [
    # Most common
    "ROAD", "STREET", "AVENUE", "CLOSE", "LANE", "DRIVE", "WAY", "COURT", "PLACE",
    "CRESCENT", "GARDENS", "GARDEN", "GROVE", "HILL", "PARK", "SQUARE", "TERRACE",
    "WALK", "MEWS", "RISE", "VIEW", "VALE", "ROW", "END", "GREEN", "FIELDS", "FIELD",
    # Water / transport
    "WHARF", "QUAY", "QUAYSIDE", "BRIDGE", "FERRY", "FORD", "HARBOUR", "HARBOR",
    "MARINA", "PIER", "DOCK", "LOCK", "LOCKS", "CANAL", "RIVER", "WATERSIDE",
    # Roads / ways
    "HIGHWAY", "BYWAY", "PARKWAY", "BOULEVARD", "CAUSEWAY", "APPROACH", "BYPASS",
    "MOTORWAY", "CARRIAGEWAY", "DUAL", "AVENUES",
    # Small / rural
    "PATH", "PATHWAY", "FOOTPATH", "TRACK", "TRAIL", "LOKE", "SNICKET", "GINNEL",
    "TWITTEN", "CHASE", "BROW", "BANK", "BANKS", "LEA", "LEAS", "LEY", "DELL",
    "DENE", "COPSE", "COPPICE", "SPINNEY", "WOOD", "WOODS", "WOODLAND", "WOODLANDS",
    "FOREST", "HEATH", "MOOR", "MEADOW", "MEADOWS", "FELL", "CRAG", "PEAK", "TOR",
    # Urban shapes
    "CIRCUS", "CIRCLE", "OVAL", "LOOP", "TRIANGLE", "PLAZA", "PIAZZA", "PRECINCT",
    "PARADE", "PROMENADE", "ARCADE", "ESPLANADE", "EMBANKMENT", "STRAND",
    "CRESCENTS", "QUADRANT",
    # Directional / positional
    "SIDE", "SIDING", "FRONT", "HEAD", "HEADS", "FOOT", "FOOTWAY", "TOP", "BOTTOM",
    # NOTE: UPPER/LOWER/NORTH/SOUTH/EAST/WEST are prefixes in UK usage, not street-type
    # suffixes ("East Kilbride" is a town, not a street). Excluded here to avoid
    # false positives.
    # Scottish / regional
    "BRAE", "BRAES", "WYND", "VENNEL", "CLOSEHEAD", "KIRK", "GAIT", "GATE", "GATES",
    "GLEN", "BEN", "LOCH", "STRATH", "CAIRN", "CROFT", "LEA", "HOWE", "MUIR",
    "NESS", "HAUGH", "KNOWE", "DYKE", "SHAW", "HOLM",
    # Welsh / Irish common
    "HEOL", "FFORDD", "MAES", "LON", "RHODFA",
    # Other / historic
    "MARKET", "MARKETPLACE", "COMMON", "COMMONS", "GREENS", "ALLEY", "ALLEYWAY",
    "PASSAGE", "PASSAGEWAY", "STEPS", "STAIRS", "YARD", "COURTYARD", "CLOISTER",
    "CLOISTERS", "GATEHOUSE", "LODGE", "HALL", "HOUSE", "MANOR", "GRANGE",
    "ABBEY", "PRIORY", "CHAPEL", "CHURCH", "MINSTER", "CATHEDRAL",
    # Geographic features used as streets
    "RIDGE", "RIDGEWAY", "DALE", "DALES", "DOWN", "DOWNS", "RISE", "RISES", "SLOPE",
    "SHORE", "BEACH", "BAY", "COVE", "CLIFF", "CLIFFS", "POINT", "PROMONTORY",
    "ISLAND", "ISLE",
    # Misc
    "LINK", "LINKS", "SPUR", "RUN", "ROUND", "REACH", "REACHES", "RYE", "RYES",
    "CHEAP", "BAR", "BARS", "CROSS", "CROSSING", "CROSSINGS", "CROSSROADS",
    "JUNCTION", "INTERCHANGE", "ROUNDABOUT", "HOLLOW", "VILLAS", "VILLA",
    "COTTAGES", "COTTAGE", "FARM", "FARMS", "BARN", "BARNS", "STABLES",
    "ORCHARD", "ORCHARDS", "GARTH", "PADDOCK", "PADDOCKS", "PASTURE", "PASTURES",
    "NOOK", "CORNER", "CORNERS", "TURN", "TURNS", "TURNPIKE", "PIKE",
    "STILE", "STILES", "BOWER", "BOWERS", "RETREAT", "HAVEN", "SANCTUARY",
    "GATEWAY", "ENTRANCE", "EXIT", "DRIVEWAY", "THOROUGHFARE",
]

# De-dupe while preserving order, and sort by length descending so longer
# alternatives match first (e.g. "PARKWAY" before "PARK", "GARDENS" before "GARDEN").
_seen = set()
_unique_types = []
for t in STREET_TYPES_LIST:
    if t not in _seen:
        _seen.add(t)
        _unique_types.append(t)
_unique_types.sort(key=len, reverse=True)
STREET_TYPES = "|".join(_unique_types)

# House number token (optional; supports ranges & joins: 90-92, 24 & 26, 1/3, 5,7, 107A)
HOUSE_TOKEN = r"(?:\d+[A-Z]?)(?:\s*(?:&|AND|/|,|-)\s*\d+[A-Z]?)*"

# Allow punctuation inside street names: apostrophes, dots, hyphens, slashes, ampersands
# (removed parentheses from the street body to stop flat-clauses like "(107, Flats 107 & 107A)"
#  being absorbed into the street name).
STREET_BODY = r"[A-Z0-9\s'’\.\-/&]+?"

# House number OPTIONAL; require a known street type at end (word-bounded).
# The greedy match happens via iterating all matches and taking the LAST one.
ADDR_PATTERN = re.compile(
    rf"(?:^|\s)({HOUSE_TOKEN})\s+({STREET_BODY}\b(?:{STREET_TYPES}))\b"
)

# Alt pattern: street WITHOUT a house number (e.g. "Riverside Walk") — used as fallback.
STREET_ONLY_PATTERN = re.compile(
    rf"(?:^|[\s,;])({STREET_BODY}\b(?:{STREET_TYPES}))\b"
)

# Welsh/Gaelic/etc. PREFIX-style street types (the suffix appears at the START of the name,
# e.g. "Heol y Dderwen", "Ffordd Las", "Lon Isa", "Maes y Coed").
PREFIX_STREET_TYPES = r"HEOL|FFORDD|MAES|LON|RHODFA"
PREFIX_STREET_PATTERN = re.compile(
    rf"(?:^|\s)({HOUSE_TOKEN})?\s*\b({PREFIX_STREET_TYPES})\s+([A-Z][A-Z\s'’\-]{{1,60}}?)(?=,|\s{{2,}}|\s+[A-Z]{{1,2}}\d|$)",
    re.I,
)

# ---- Comprehensive UK block / sub-building patterns ----
# Covers: Flat(s), Apartment(s), Unit(s), Block, Building, House, Suite, Room, Floor, Level,
# Penthouse, Studio, Mansion(s), Maisonette, Annex(e), Dwelling, Lot, Chalet, Cabin,
# Basement, Ground/First/Second/Third floor, Rear/Front of, Stairwell, Tower, Court(s).
BLOCK_KEYWORDS = (
    r"FLATS?|APTS?|APARTMENTS?|UNITS?|UNIT|BLOCKS?|BLOCK|BLK|"
    r"BUILDINGS?|HOUSES?|HOUSE|SUITES?|ROOMS?|FLOORS?|LEVELS?|"
    r"PENTHOUSES?|STUDIOS?|MANSIONS?|MAISONETTES?|ANNEXES?|ANNEXE|ANNEX|"
    r"DWELLINGS?|LOTS?|CHALETS?|CABINS?|BASEMENTS?|GROUND\s+FLOOR|"
    r"FIRST\s+FLOOR|SECOND\s+FLOOR|THIRD\s+FLOOR|FOURTH\s+FLOOR|"
    r"FIFTH\s+FLOOR|TOP\s+FLOOR|LOWER\s+GROUND|UPPER\s+GROUND|"
    r"REAR\s+OF|FRONT\s+OF|SIDE\s+OF|ABOVE|BEHIND|"
    r"STAIRWELLS?"
)

BLOCK_PATTERN = re.compile(
    rf"\b(?:{BLOCK_KEYWORDS})\b[^,)]{{0,120}}",
    re.I,
)

# Named building pattern: "[Title Words] [building keyword]" at the start of the
# address string or immediately after a comma. Captures things like "Sissulu Court",
# "Nelson House", "Maple Lodge" that are building names, not street or unit descriptors.
NAMED_BUILDING_KEYWORDS = (
    r"HOUSE|LODGE|HALL|TOWER|COURT|MANSIONS?|BUILDINGS?|"
    r"MILLS?|BARN|GRANGE|VILLAS?|COTTAGE|FARM|MANOR|ABBEY|PRIORY|POINT|HEIGHTS?"
)
NAMED_BUILDING_PATTERN = re.compile(
    rf"(?:^|(?<=,\s))([A-Z][A-Za-z''\-]+(?:\s+[A-Z][A-Za-z''\-]+){{0,4}})\s+\b({NAMED_BUILDING_KEYWORDS})\b",
    re.I,
)

LONDON_AREAS = {"E", "EC", "N", "NW", "SE", "SW", "W", "WC"}


def normalise_spaces(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "")).strip()


def titlecase_street(s: str) -> str:
    if not s:
        return s
    s = s.title()
    s = re.sub(r"\bAnd\b", "and", s)
    s = re.sub(r"\bO'(\w)", lambda m: f"O'{m.group(1).upper()}", s)
    # Preserve common lowercase connectors
    s = re.sub(r"\bOf\b", "of", s)
    s = re.sub(r"\bThe\b(?!\s*$)", "the", s)
    return s


def extract_postcode(s: str):
    """Return the LAST postcode in the string, and index span if found."""
    last = None
    if not s:
        return None, None
    for m in POSTCODE_RE.finditer(s):
        last = m
    if last:
        return last.group(0).upper(), (last.start(), last.end())
    return None, None


def postcode_area(pc):
    if not pc:
        return None
    m = re.match(r"([A-Z]{1,2})\d", pc, re.I)
    return m.group(1).upper() if m else None


def is_london_postcode(pc) -> bool:
    area = postcode_area(pc)
    return bool(area and area in LONDON_AREAS)


def is_valid_uk_postcode(pc) -> bool:
    """Tight check for full UK postcode."""
    if not pc:
        return False
    return bool(re.fullmatch(r"[A-Z]{1,2}\d{1,2}[A-Z]?\s?\d[A-Z]{2}", pc, re.I))


# ---------- Flats / block parsing ----------

def extract_flat_tokens(text: str) -> dict:
    """Extract flat/unit tokens from phrases like 'Flats A to C', 'Flats 1 & 2',
    'Flats 54 and 56', '2, Flats, A & B' etc.
    Works on both paren-bounded text and bare BLOCK_PATTERN matches."""
    m = re.search(r"\b(FLATS?|UNITS?|FLAT|UNIT|APARTMENTS?|APTS?)\b\s*,?\s*(.+)", text, re.I)
    if not m:
        return {}

    tail = m.group(2).strip()

    # Truncate at a standalone house-number that starts the real street
    # e.g. "A to C 141 Upper Brockley" -> stop before "141 Upper"
    trunc = re.search(r"(?<=\s)\d+\s+[A-Z][a-z]", tail)
    if trunc:
        tail = tail[:trunc.start()].strip()

    # Also drop postcodes and anything after
    pc_trunc = POSTCODE_RE.search(tail)
    if pc_trunc:
        tail = tail[:pc_trunc.start()].strip()

    tail = tail.strip(") ,;")
    if not tail:
        return {}

    # Normalise connectors
    tail_norm = re.sub(r"\s+to\s+",  "-",   tail, flags=re.I)
    tail_norm = re.sub(r"\s+and\s+", " & ", tail_norm, flags=re.I)
    tail_norm = re.sub(r"\s*&\s*",   " & ", tail_norm)
    tail_norm = re.sub(r"\s*,\s*",   ",",   tail_norm)

    mrange = re.match(r"^([A-Z]|\d+)\s*-\s*([A-Z]|\d+)$", tail_norm, re.I)
    if mrange:
        a, b = mrange.group(1).upper(), mrange.group(2).upper()
        ttype = "range_letters" if (len(a) == 1 and len(b) == 1 and a.isalpha() and b.isalpha()) else "range_numbers"
        return {"display": f"{a} - {b}", "tokens": [a, b], "type": ttype}

    parts = re.split(r"\s*(?:&|/|,)\s*", tail_norm)
    parts = [p.strip().upper() for p in parts if p.strip()]
    if not parts:
        return {}

    if all(re.match(r"^\d+$", p) for p in parts):
        ttype = "list_numbers"
    elif all(re.match(r"^[A-Z]$", p) for p in parts):
        ttype = "list_letters"
    else:
        ttype = "list_mixed"

    display = " & ".join(parts)
    return {"display": display, "tokens": parts, "type": ttype}


def normalise_block_and_unit(block_raw):
    """Accept either a raw BLOCK_PATTERN match or the full parenthesised text.
    Returns (block_string, flat_info_dict)."""
    if not block_raw:
        return None, {}
    b = block_raw.strip().strip("() ,;-\"'")
    b = re.sub(r"\s*[:#]\s*", " ", b)
    b = re.sub(r"\bBlk\b", "Block", b, flags=re.I)

    flat_info = extract_flat_tokens(b)

    if flat_info:
        disp = flat_info["display"]
        prefix = "Flats" if ("range" in flat_info.get("type","") or len(flat_info["tokens"]) > 1) else "Flat"
        block_str = f"{prefix} {disp}"
    else:
        # No unit tokens — keep cleaned keyword(s), drop leading "number, "
        b_clean = re.sub(r"^[\d\s,]+(?=[A-Za-z])", "", b).strip()
        block_str = b_clean if b_clean else b

    return block_str.title(), flat_info


# ---------- locality split ----------

def split_locality_to_lines(locality):
    if not locality:
        return "", "", ""
    parts = re.split(r"\s{2,}|,|;|/|\s-\s", locality)
    parts = [p.strip() for p in parts if p and p.strip()]
    if not parts:
        parts = [locality.strip()]
    parts = [p.title() for p in parts]
    p1 = parts[0] if len(parts) >= 1 else ""
    p2 = parts[1] if len(parts) >= 2 else ""
    p3 = parts[2] if len(parts) >= 3 else ""
    return p1, p2, p3


# ---------- confidence scoring ----------

def score_confidence(parsed: dict, original: str) -> tuple[str, list]:
    """
    Return (confidence: 'High'|'Medium'|'Low', list of issue flags).

    High   – postcode found + street parsed with a recognised UK suffix.
    Medium – parsed something but with at least one uncertainty (unusual
             street type, no building number, fallback matcher used, etc.).
    Low    – postcode missing OR street completely unparsed; treat output
             as unreliable and review manually.
    """
    flags = []

    pc = parsed.get("postcode", "")
    has_postcode = bool(pc)
    if not pc:
        flags.append("no_postcode")
    elif not is_valid_uk_postcode(pc):
        flags.append("malformed_postcode")

    line1 = parsed.get("address line 1", "")
    has_street = bool(line1)
    if not line1:
        flags.append("no_street")
    else:
        if not re.search(rf"\b(?:{STREET_TYPES})\b", line1, re.I):
            flags.append("unusual_street_type")

    if not parsed.get("building_number"):
        flags.append("no_building_number")

    if not parsed.get("town_or_city"):
        flags.append("no_town_or_city")

    if original and len(original.strip()) < 15:
        flags.append("very_short_input")

    if original and not has_street and not has_postcode:
        flags.append("unparseable")

    # Three-tier classification
    if not has_postcode or not has_street:
        label = "Low"
    elif flags:
        label = "Medium"
    else:
        label = "High"

    return label, flags


# ---------- main parser ----------

def parse_address(full: str, apply_rules: bool = True) -> dict:
    original = full if isinstance(full, str) else str(full) if full is not None else ""

    # 0) Rule override
    if apply_rules:
        key = rule_key(original)
        rule = st.session_state.rules.get(key)
        if rule:
            out = dict(rule)
            out["confidence"] = "High"
            out["confidence_flags"] = "user_rule"
            return out

    s = normalise_spaces(original)

    if not s:
        return {
            "building_number": "",
            "address line 1": "",
            "address line 2": "",
            "address line 3": "",
            "address line 4": "",
            "town_or_city": "",
            "postcode": "",
            "block": "",
            "confidence": "Low",
            "confidence_flags": "empty_input",
        }

    # 1) Postcode anchor (last one)
    postcode, span = extract_postcode(s)
    s2 = s[: span[0]].strip() if span else s

    # 2) Block info & flat tokens
    # Prefer a parenthesised bloc clause — it gives us the full content including
    # comma-separated tokens like "(2, Flats, A & B)" or "(Flats 54 and 56)".
    # Fall back to the bare BLOCK_PATTERN match for non-parenthesised blocks.
    block = None
    flat_info = {}
    block_from_parens = False   # used in building_number decision
    PAREN_BLOCK = re.compile(
        rf"\(([^)]*\b(?:{BLOCK_KEYWORDS})\b[^)]*?)\)",
        re.I,
    )
    mparen = PAREN_BLOCK.search(s)
    mblock = BLOCK_PATTERN.search(s)
    if mparen:
        block, flat_info = normalise_block_and_unit(mparen.group(1))
        block_from_parens = True
    elif mblock:
        block, flat_info = normalise_block_and_unit(mblock.group(0))

    # Named building check: "[Title Words] [Court/House/Tower/etc.]" at the start
    # of the address or after a comma — e.g. "Sissulu Court", "Nelson House".
    # Only apply when no parenthesised block clause was found, and the result
    # gives a richer label than a bare keyword like "Court".
    # Named building goes into address line 4, not block.
    # E.g. "Sissulu Court" from "Sissulu Court, Redclyffe Road..." -> line4 = "Sissulu Court"
    named_building = ""
    mnb = NAMED_BUILDING_PATTERN.search(s)
    if mnb and not block_from_parens:
        nb_label = (mnb.group(1) + " " + mnb.group(2)).title()
        # Only use if block is empty or just the bare keyword alone
        if not block or block.strip().lower() == mnb.group(2).strip().lower():
            named_building = nb_label
            block = None  # clear the bare keyword

    # 2a) Scrub flat-clause noise from the working string BEFORE street matching.
    # Things like "(107, Flats 107 & 107A)" or "(19, Flat 1 & 2)" should not be
    # absorbed into the street name. Strip any parenthesised blob that contains
    # a flat/unit keyword.
    s2_clean = re.sub(
        rf"\([^)]*\b(?:{BLOCK_KEYWORDS})\b[^)]*\)",
        " ",
        s2,
        flags=re.I,
    )
    # Also strip "Flats/Unit/Flat/Apt + tokens" phrase that precedes a real house-
    # number-and-street. This handles both:
    #   "Flats 107 & 107A 107 Arngask Road"  (no comma)
    #   "Flat 4b, 17 Lansdowne Crescent"      (comma before the real street)
    # We only strip keywords that take a unit identifier (Flat/Flats/Apt/etc.);
    # we do NOT strip keywords like "Penthouse" or "Ground floor" that stand alone,
    # because their trailing text IS the real street.
    UNIT_TAKING = r"FLATS?|APTS?|APARTMENTS?|UNITS?|UNIT|BLOCKS?|BLOCK|BLK|SUITES?|ROOMS?|STUDIOS?|MAISONETTES?|ANNEXES?|ANNEXE|ANNEX|DWELLINGS?|LOTS?|FLOORS?|LEVELS?"
    s2_clean = re.sub(
        rf"\b(?:{UNIT_TAKING})\b\s+[A-Z0-9][A-Z0-9\s&/\-]{{0,30}}?(?=,?\s*\d+\s+[A-Z])",
        " ",
        s2_clean,
        flags=re.I,
    )
    # Clean up any leftover leading comma from the substitution
    s2_clean = re.sub(r"^\s*,\s*", "", s2_clean)
    s2_clean = re.sub(r"\s*,\s*,", ",", s2_clean)
    s2_clean = normalise_spaces(s2_clean)

    # 3) Find the street. Try in priority order:
    #    (a) house-number + known UK street-type suffix (strongest signal, take LAST match)
    #    (b) Welsh/Gaelic prefix-style street (e.g. "Heol y Dderwen")
    #    (c) street-type suffix without a house number (e.g. "Riverside Walk" alone)
    house = ""
    address_line_1 = ""
    remainder = s2_clean.upper()
    used_fallback = False

    # (a) house + suffix
    m2 = None
    for m2 in ADDR_PATTERN.finditer(s2_clean.upper()):
        pass
    if m2:
        house = (m2.group(1) or "").strip()
        street_raw = m2.group(2).strip()
        street_raw = re.sub(rf"^[\s,)\]]*{HOUSE_TOKEN}\s+", "", street_raw)
        house = re.sub(r"^(\d+[A-Z]?)\s+\1\b", r"\1", house)
        street_tc = titlecase_street(street_raw)
        address_line_1 = (f"{house} {street_tc}".strip() if house else street_tc)
        remainder = s2_clean.upper()[m2.end():].strip(" ,")
    else:
        # (b) Welsh/Gaelic prefix style
        mp = None
        for mp in PREFIX_STREET_PATTERN.finditer(s2_clean):
            pass
        if mp:
            house = (mp.group(1) or "").strip()
            prefix = mp.group(2).title()
            name = mp.group(3).strip().title()
            street_tc = f"{prefix} {name}".strip()
            address_line_1 = (f"{house} {street_tc}".strip() if house else street_tc)
            remainder = s2_clean[mp.end():].strip(" ,").upper()
        else:
            # (c) street-type only, no house number (e.g. "Riverside Walk, Leeds")
            m3 = None
            for m3 in STREET_ONLY_PATTERN.finditer(s2_clean.upper()):
                pass
            if m3:
                street_raw = m3.group(1).strip()
                address_line_1 = titlecase_street(street_raw)
                remainder = s2_clean.upper()[m3.end():].strip(" ,")
                used_fallback = True
            else:
                # (d) Last-resort: "number + 1–6 capitalised words" anywhere in the
                #     cleaned string. Catches streets whose suffix isn't in our list
                #     (e.g. "30 St Mary Axe", "22 The Mall").
                m4 = None
                for m4 in re.finditer(
                    rf"\b({HOUSE_TOKEN})\s+([A-Z][A-Za-z'’\-]+(?:\s+[A-Z][A-Za-z'’\-]+){{0,5}})",
                    s2_clean,
                ):
                    pass
                if m4:
                    house = m4.group(1).strip()
                    street_raw = m4.group(2).strip()
                    address_line_1 = f"{house} {titlecase_street(street_raw)}".strip()
                    remainder = s2_clean[m4.end():].strip(" ,").upper()
                    used_fallback = True
                else:
                    address_line_1 = ""
                    remainder = s2_clean.upper()
                    used_fallback = True

    # 4) Locality leftovers -> address line 2–4
    remainder = re.sub(r"[^A-Z\s'’\.\-/&()]", " ", remainder)
    remainder = re.sub(r"\s+", " ", remainder).strip()
    locality = remainder.title() if remainder else ""
    line2, line3, line4 = split_locality_to_lines(locality)

    # If a named building was detected, put it in address line 4
    # (shift existing line4 down only if it was empty, otherwise it overwrites)
    if named_building and not line4:
        line4 = named_building
    elif named_building and not line3:
        line3 = named_building
    elif named_building and not line2:
        line2 = named_building

    # 5) Town/City rule
    town_or_city = "London" if is_london_postcode(postcode) else (line2 or "")

    # 6) Building number decision
    #
    # Rules:
    #   - Letter-type flats (A & B, A - C): building_number = street house number.
    #     If no house number exists, fall back to the flat display.
    #   - Number-type flats whose tokens all share the street house root
    #     (e.g. "Flats 107 & 107A" when house is "107", "Flat 1 & 2" when house is "19"):
    #     building_number = street house number (flats are sub-identifiers, not the address).
    #   - Number-type flats that ARE effectively the building range
    #     (e.g. "Flats 54 & 56" when house is "54 - 56"):
    #     building_number = the house/range from the street match.
    #   In all cases the flat detail lives in the block column.

    def flat_type(fi):
        return fi.get("type", "") if fi else ""

    def flats_are_letters(fi):
        return "letter" in flat_type(fi)

    def flats_share_house_root(house_num, fi):
        """True when every flat token starts with the same root digit as the house."""
        if not house_num or not fi:
            return False
        base = re.match(r"^(\d+)", house_num)
        if not base:
            return False
        root = base.group(1)
        return all(re.match(rf"^{root}\b", t) for t in fi.get("tokens", []))

    if not flat_info:
        building_number = house
    elif flats_are_letters(flat_info):
        # When the flat clause was inside parens alongside a house number,
        # the house number is the building identifier (e.g. "(2, Flats A & B)").
        # When it appeared inline before the street (e.g. "Flats A to C 141 High St"),
        # the flat range IS the building identifier.
        if block_from_parens and house:
            building_number = house
        else:
            building_number = flat_info["display"] if flat_info["display"] else house
    elif flats_share_house_root(house, flat_info):
        # e.g. "Flats 107 & 107A" with house "107" — keep "107" as building number
        building_number = house
    else:
        # e.g. "Flats 54 & 56" with house "54 - 56" — the street range is the building number
        building_number = house if house else flat_info["display"]

    parsed = {
        "building_number": building_number,
        "address line 1": address_line_1,
        "address line 2": line2,
        "address line 3": line3,
        "address line 4": line4,
        "town_or_city": town_or_city,
        "postcode": (postcode or ""),
        "block": (block or ""),
    }

    label, flags = score_confidence(parsed, original)
    if used_fallback and address_line_1:
        flags.append("no_house_number_matched")
        # Fallback match means we are not fully certain — cap at Medium
        if label == "High":
            label = "Medium"
    parsed["confidence"] = label
    parsed["confidence_flags"] = ",".join(flags) if flags else "ok"
    return parsed


# =========================================================
# Sidebar
# =========================================================
with st.sidebar:
    st.header("Options")
    sample_toggle = st.toggle("Use sample data", value=False)
    conf_filter = st.selectbox(
        "Filter rows by confidence",
        ["All rows", "Low only", "Low + Medium"],
        index=0,
    )

    st.markdown("---")
    st.subheader("Custom rules")
    st.caption(
        f"**{len(st.session_state.rules)}** saved rule(s). "
        "Rules are matched by the normalised original address string."
    )
    if st.button("Clear all rules"):
        st.session_state.rules = {}
        save_rules({})
        st.success("All rules cleared.")

    if st.session_state.rules:
        with st.expander("View saved rules"):
            for k, v in list(st.session_state.rules.items())[:50]:
                st.code(f"{k[:80]}{'…' if len(k) > 80 else ''}\n→ {v.get('address line 1','')}, {v.get('postcode','')}", language=None)

# =========================================================
# Load data
# =========================================================
@st.cache_data(show_spinner=False)
def load_file(upload) -> pd.DataFrame:
    if upload.name.lower().endswith(".csv"):
        return pd.read_csv(upload)
    return pd.read_excel(upload)


if sample_toggle:
    df = pd.DataFrame(
        [
            {"address": "BROCKLEY ROAD(141), BROCKLEY, SE4 Flats A to C 141 Upper Brockley Road Brockley  SE4 1TF"},
            {"address": "Arngask Rd, SE6 (107, Flats 107 & 107A) 107 ARNGASK ROAD  CATFORD  SE6 1XZ"},
            {"address": "Bargery Road, SE6 (19, Flat 1 & 2) 19 BARGERY ROAD  CATFORD  SE6 2LJ"},
            {"address": "Lewisham Park, SE13 (24) 24 LEWISHAM PARK  LEWISHAM  SE13 6QZ"},
            {"address": "Flat 3, The Old Mill, 22 Riverside Walk, Leeds LS1 4AB"},
            {"address": "Penthouse, 1-3 Canada Square, Canary Wharf, London E14 5AB"},
            {"address": "something totally broken and unparseable xyz"},
        ]
    )
else:
    upload = st.file_uploader("Upload CSV or Excel", type=["csv", "xlsx", "xls"])
    if upload is not None:
        df = load_file(upload)
    else:
        df = None

if df is None:
    st.info("Upload a file or turn on 'Use sample data' in the sidebar.")
    st.stop()

# =========================================================
# Column selection
# =========================================================
st.subheader("1) Choose column(s)")
cols = list(df.columns)

# Smart default: pick first column containing "address", else the first column
default_addr_idx = 0
for i, c in enumerate(cols):
    if "address" in str(c).lower():
        default_addr_idx = i
        break

address_col = st.selectbox(
    "Address text column",
    options=cols,
    index=default_addr_idx,
)

# Smart default for postcode col
pc_options = ["<none>"] + cols
default_pc_idx = 0
for i, c in enumerate(cols):
    if "postcode" in str(c).lower() or "post_code" in str(c).lower() or "zip" in str(c).lower():
        default_pc_idx = i + 1
        break

postcode_col = st.selectbox(
    "(Optional) Separate postcode column",
    options=pc_options,
    index=default_pc_idx,
)

run = st.button("Clean addresses", type="primary")

# =========================================================
# Run parsing
# =========================================================
if run or st.session_state.get("parsed_df") is not None:

    if run:
        work = df.copy()
        full_strings = work[address_col].astype(str)
        if postcode_col != "<none>":
            pc_series = work[postcode_col].fillna("").astype(str)
            need_pc = ~full_strings.str.contains(POSTCODE_RE)
            full_strings = full_strings.where(~need_pc, (full_strings + " " + pc_series).str.strip())

        parsed = full_strings.apply(parse_address).apply(pd.Series)

        if postcode_col != "<none>":
            parsed["postcode"] = parsed["postcode"].where(
                parsed["postcode"].ne(""), work[postcode_col].fillna("")
            )

        original_cols = work.columns.tolist()
        clashes = {c: f"original_{c}" for c in original_cols if c in parsed.columns}
        work_safe = work.rename(columns=clashes)
        if address_col in work_safe.columns:
            work_safe = work_safe.rename(columns={address_col: "original_address"})

        output_cols = [
            "building_number",
            "address line 1",
            "address line 2",
            "address line 3",
            "address line 4",
            "town_or_city",
            "postcode",
            "block",
            "confidence",
            "confidence_flags",
        ]
        output = pd.concat([work_safe, parsed[output_cols]], axis=1)

        if output.columns.duplicated().any():
            output = output.loc[:, ~output.columns.duplicated()].copy()

        st.session_state.parsed_df = output
        st.session_state.address_col_name = "original_address"

    output = st.session_state.parsed_df

    # ----- Summary stats -----
    st.subheader("2) Results")
    n_low  = int((output["confidence"] == "Low").sum())
    n_med  = int((output["confidence"] == "Medium").sum())
    n_high = int((output["confidence"] == "High").sum())

    c1, c2, c3, c4, c5 = st.columns(5)
    with c1:
        st.metric("Total rows", len(output))
    with c2:
        st.metric("🟢 High", n_high)
    with c3:
        st.metric("🟡 Medium", n_med)
    with c4:
        st.metric("🔴 Low", n_low)
    with c5:
        st.metric("Rules active", len(st.session_state.rules))

    # Apply filter from sidebar
    display_df = output
    if conf_filter == "Low only":
        display_df = output[output["confidence"] == "Low"]
    elif conf_filter == "Low + Medium":
        display_df = output[output["confidence"].isin(["Low", "Medium"])]

    # Large-dataset safe display: plain st.dataframe with column_config for confidence.
    # No Pandas Styler — it has a cell-count limit that fails on big datasets.
    PAGE_SIZE = 500
    total_rows = len(display_df)
    if total_rows > PAGE_SIZE:
        max_page = max(1, (total_rows - 1) // PAGE_SIZE + 1)
        page = st.number_input(
            f"Page (showing {PAGE_SIZE} rows at a time, {total_rows} total)",
            min_value=1, max_value=max_page, value=1, step=1,
        )
        page_df = display_df.iloc[(page - 1) * PAGE_SIZE : page * PAGE_SIZE]
    else:
        page_df = display_df

    st.dataframe(
        page_df,
        use_container_width=True,
        column_config={
            "confidence": st.column_config.SelectboxColumn(
                "Confidence",
                options=["High", "Medium", "Low"],
                width="small",
            ),
            "original_address": st.column_config.TextColumn("Original address", width="large"),
            "address line 1":   st.column_config.TextColumn("Address line 1"),
            "postcode":         st.column_config.TextColumn("Postcode", width="small"),
        },
    )

    # =========================================================
    # Rule editor: let user correct any row -> saved as rule
    # =========================================================
    st.subheader("3) Teach the parser (add a rule)")
    st.caption(
        "If an address was parsed wrongly, pick the row, set the correct values, "
        "and save it as a rule. The parser will use that rule next time it sees the same input."
    )

    # Offer Low-confidence rows first, then Medium, then High
    idx_low  = output.index[output["confidence"] == "Low"].tolist()
    idx_med  = output.index[output["confidence"] == "Medium"].tolist()
    idx_high = output.index[output["confidence"] == "High"].tolist()
    ordered_idx = idx_low + idx_med + idx_high

    CONF_ICON = {"Low": "🔴", "Medium": "🟡", "High": "🟢", "": "⚪"}
    picked = st.selectbox(
        "Choose a row to review / correct",
        options=ordered_idx,
        format_func=lambda i: (
            f"{CONF_ICON.get(str(output.loc[i, 'confidence']), '⚪')} "
            f"[{output.loc[i, 'confidence']}] "
            f"{str(output.loc[i, 'original_address'])[:100]}"
        ),
    )

    if picked is not None:
        row = output.loc[picked]
        with st.form(f"rule_form_{picked}"):
            st.markdown(f"**Original:** `{row['original_address']}`")
            conf_icon = CONF_ICON.get(str(row["confidence"]), "⚪")
            st.markdown(f"**Confidence:** {conf_icon} `{row['confidence']}`  \n**Flags:** `{row['confidence_flags']}`")
            cc1, cc2 = st.columns(2)
            with cc1:
                new_building = st.text_input("building_number", value=str(row["building_number"] or ""))
                new_l1 = st.text_input("address line 1", value=str(row["address line 1"] or ""))
                new_l2 = st.text_input("address line 2", value=str(row["address line 2"] or ""))
                new_l3 = st.text_input("address line 3", value=str(row["address line 3"] or ""))
            with cc2:
                new_l4 = st.text_input("address line 4", value=str(row["address line 4"] or ""))
                new_town = st.text_input("town_or_city", value=str(row["town_or_city"] or ""))
                new_pc = st.text_input("postcode", value=str(row["postcode"] or ""))
                new_block = st.text_input("block", value=str(row["block"] or ""))

            submitted = st.form_submit_button("💾 Save as rule & re-apply", type="primary")
            if submitted:
                key = rule_key(row["original_address"])
                st.session_state.rules[key] = {
                    "building_number": new_building,
                    "address line 1": new_l1,
                    "address line 2": new_l2,
                    "address line 3": new_l3,
                    "address line 4": new_l4,
                    "town_or_city": new_town,
                    "postcode": new_pc,
                    "block": new_block,
                }
                save_rules(st.session_state.rules)

                # Re-apply rules to ALL rows in current output
                for i in output.index:
                    k = rule_key(output.loc[i, "original_address"])
                    r = st.session_state.rules.get(k)
                    if r:
                        for col, val in r.items():
                            output.at[i, col] = val
                        output.at[i, "confidence"] = "High"
                        output.at[i, "confidence_flags"] = "user_rule"

                st.session_state.parsed_df = output
                st.success(f"Rule saved. Now {len(st.session_state.rules)} rule(s) active.")
                st.rerun()

    # =========================================================
    # Downloads
    # =========================================================
    st.subheader("4) Download")
    csv_bytes = output.to_csv(index=False).encode("utf-8")
    st.download_button(
        "Download CSV",
        data=csv_bytes,
        file_name="cleaned_addresses.csv",
        mime="text/csv",
    )

    bio = io.BytesIO()
    with pd.ExcelWriter(bio, engine="xlsxwriter") as writer:
        output.to_excel(writer, sheet_name="Cleaned", index=False)
    st.download_button(
        "Download Excel",
        data=bio.getvalue(),
        file_name="cleaned_addresses.xlsx",
        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )

    # Export rules
    if st.session_state.rules:
        st.download_button(
            "Download rules (JSON)",
            data=json.dumps(st.session_state.rules, indent=2).encode("utf-8"),
            file_name="address_rules.json",
            mime="application/json",
        )

    # Import rules
    rules_upload = st.file_uploader("Import rules JSON (merges with existing)", type=["json"])
    if rules_upload is not None:
        try:
            incoming = json.loads(rules_upload.read().decode("utf-8"))
            if isinstance(incoming, dict):
                st.session_state.rules.update(incoming)
                save_rules(st.session_state.rules)
                st.success(f"Imported {len(incoming)} rule(s). Total: {len(st.session_state.rules)}.")
            else:
                st.error("Rules file must be a JSON object mapping key -> address fields.")
        except Exception as e:
            st.error(f"Could not parse rules: {e}")

    st.caption(
        "**How it works**: last postcode is the anchor; the last 'house number + UK street-type' match "
        "becomes address line 1; locality leftovers fill address line 2–4; 'London' is set for London postcodes. "
        "Block phrases (Flat, Apartment, Unit, Block, Penthouse, Studio, Maisonette, floor descriptors, etc.) "
        "are captured separately. "
        "**Confidence** — 🟢 High: postcode and street found cleanly; "
        "🟡 Medium: parsed but with uncertainty (unusual street type, no building number, fallback matcher used, etc.); "
        "🔴 Low: postcode or street missing — review manually. "
        "Custom rules you save always override the parser for matching inputs."
    )
else:
    st.info("Set your columns and press **Clean addresses** to parse.")
