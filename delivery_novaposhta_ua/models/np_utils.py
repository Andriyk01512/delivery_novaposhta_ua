import itertools
import math
import re
from datetime import datetime
from urllib.parse import urlsplit

import pytz

from odoo import _
from odoo.exceptions import ValidationError
from odoo.tools.misc import formatLang

from . import np_constants as const


# Prefix put in a phone field in advance: the manager types the 10 digits that follow (0670001234).
PHONE_PREFIX = "+38"
# Digits, spaces, brackets and hyphens, and a plus only at the start: anything else (letters) is refused.
_PHONE_TEXT = re.compile(r"^\+?[\d\s()\-]*$")


def phone_is_empty(phone):
    """True for no phone and for the bare prefix '+38' (nothing typed after it)."""
    return re.sub(r"\s", "", phone or "") in ("", PHONE_PREFIX)


def normalize_phone(phone):
    """Return phone as +380XXXXXXXXX, or None when it is not a Ukrainian number: strictly +380 and
    9 digits (12 digits), written as 0XXXXXXXXX, 380XXXXXXXXX, 80XXXXXXXXXX or +380XXXXXXXXX (spaces,
    brackets and hyphens are ignored; letters and other characters are refused). A whole number pasted
    after the '+38' put in the field in advance ('+38+38 (067) 000-12-34', '+38380670001234') is read too."""
    text = (phone or "").strip()
    number = _normalize_phone_text(text)
    if number is None and text.startswith(PHONE_PREFIX):
        number = _normalize_phone_text(text[len(PHONE_PREFIX):].strip())
    return number


def _normalize_phone_text(text):
    if not _PHONE_TEXT.match(text):
        return None
    digits = re.sub(r"\D", "", text)
    if text.startswith("+") and not digits.startswith("380"):
        return None
    if len(digits) == 10 and digits.startswith("0"):
        digits = "38" + digits
    elif len(digits) == 11 and digits.startswith("80"):
        digits = "3" + digits
    if len(digits) == 12 and digits.startswith("380"):
        return "+" + digits
    return None


def edrpou_digits(code):
    """The digits of an EDRPOU (8 digits, an organization) or RNOKPP (10 digits, a sole proprietor)
    code, or None when the format is wrong. Spaces, hyphens and the 'UA' prefix of the Tax ID are
    ignored. The check digit is not checked here (normalize_edrpou)."""
    text = re.sub(r"[\s-]", "", code or "").upper()
    if text.startswith("UA"):
        text = text[2:]
    return text if text.isdigit() and len(text) in (8, 10) else None


def edrpou_check_digit_ok(digits):
    """True when the check digit of 8 / 10 digits is right (python-stdnum, a dependency of Odoo:
    stdnum.ua.edrpou / stdnum.ua.rntrc). Without the library nothing is refused."""
    try:
        from stdnum.ua import edrpou, rntrc
    except ImportError:   # pragma: no cover - python-stdnum is installed with Odoo
        return True
    return (edrpou if len(digits) == 8 else rntrc).is_valid(digits)


def normalize_edrpou(code):
    """The code as digits when its format and check digit are right, else None."""
    digits = edrpou_digits(code)
    return digits if digits and edrpou_check_digit_ok(digits) else None


def phone_for_api(phone):
    """Phone in the form Nova Poshta expects (380XXXXXXXXX); raises on a bad number."""
    normalized = normalize_phone(phone)
    if not normalized:
        raise ValidationError(_("Phone must have the format +380XXXXXXXXX (10 digits after +38)."))
    return normalized[1:]


def parse_np_date(value):
    """NP date text ('21.11.2026', '2026-11-21', with or without time) -> date or False."""
    if not value or not isinstance(value, str):
        return False
    parsed = _parse_np(value.strip(), _NP_DATETIME_FORMATS + _NP_DATE_FORMATS)
    return parsed.date() if parsed else False


# "dd-mm-YYYY HH:MM:SS" is ScheduledDeliveryDate of the real API (probe of 19.11.2026).
_NP_DATETIME_FORMATS = ("%d-%m-%Y %H:%M:%S", "%d.%m.%Y %H:%M:%S", "%Y-%m-%d %H:%M:%S")
_NP_DATE_FORMATS = ("%d.%m.%Y", "%d-%m-%Y", "%Y-%m-%d")


def _parse_np(text, formats):
    for fmt in formats:
        try:
            parsed = datetime.strptime(text, fmt)
        except ValueError:
            continue
        return parsed if parsed.year >= 2000 else False   # "0001-01-01": NP has no date
    return False


def _kyiv_timezone():
    try:
        return pytz.timezone("Europe/Kyiv")
    except pytz.UnknownTimeZoneError:   # old time zone data
        return pytz.timezone("Europe/Kiev")


def parse_np_datetime(value):
    """NP date with time (Kyiv time) -> naive UTC datetime for Odoo; False without a time."""
    if not value or not isinstance(value, str):
        return False
    local = _parse_np(value.strip(), _NP_DATETIME_FORMATS)
    if not local:
        return False
    return _kyiv_timezone().localize(local).astimezone(pytz.utc).replace(tzinfo=None)


def format_np_delivery(moment, date):
    """"dd.mm.yyyy HH:MM" in Kyiv time (as the NP account shows it), whatever the user's time zone;
    only the date while the time is unknown; False without both."""
    if moment:
        return pytz.utc.localize(moment).astimezone(_kyiv_timezone()).strftime("%d.%m.%Y %H:%M")
    return date.strftime("%d.%m.%Y") if date else False


FOOT_IN_METERS = 0.3048


def uses_feet(env):
    """True when the database keeps dimensions in feet (otherwise millimeters), see NOTES."""
    return env["ir.config_parameter"].sudo().get_param("product.volume_in_cubic_feet") in ("1", "True", "true")


def length_uom_name(env):
    return "ft" if uses_feet(env) else "mm"


def np_dims_to_mm(*values):
    """Normalize NP package dimensions to millimeters whatever the environment.

    The emulator returns meters (0.2), the production API millimeters (170). If the largest
    side is at most ~5 it cannot be millimeters (a 5 mm box does not exist), so it is meters.
    """
    nums = []
    for value in values:
        try:
            nums.append(float(value or 0))
        except (TypeError, ValueError):
            nums.append(0.0)
    factor = 1000.0 if max(nums or [0.0]) <= 5 else 1.0
    return [round(n * factor, 2) for n in nums]


def mm_to_odoo_length(env, mm):
    """Millimeters -> length unit of package types in this database."""
    if uses_feet(env):
        return round(mm / 1000.0 / FOOT_IN_METERS, 4)
    return mm


# A parcel side above this is not a real Nova Poshta parcel (data error): never send it.
MAX_SIDE_M = 2.0


def odoo_length_to_cm(env, value):
    """Convert a package dimension of this database into centimeters (for Nova Poshta requests)."""
    value = value or 0.0
    if uses_feet(env):
        return round(value * FOOT_IN_METERS * 100, 2)
    return round(value / 10, 2)


def odoo_length_to_m(env, value):
    """Convert a package dimension of this database into meters."""
    value = value or 0.0
    if uses_feet(env):
        return value * FOOT_IN_METERS
    return value / 1000.0


def package_volume_m3(env, package):
    """Volume of a package type in cubic meters (0 if a dimension is missing)."""
    if not package:
        return 0.0
    dims = [odoo_length_to_m(env, package[f]) for f in ("packaging_length", "width", "height")]
    return round(dims[0] * dims[1] * dims[2], 6)


def volumetric_weight_kg(seat):
    """Volumetric weight of an OptionsSeat place (information only): length x width x height in cm
    / 4000, or the volume in m3 x 250 when there are no dimensions (novaposhta.ua/en/send/from-branch).
    0.0 if the seat has neither."""
    try:
        dims = [float(seat.get(k) or 0) for k in ("volumetricLength", "volumetricWidth", "volumetricHeight")]
        volume = float(seat.get("volumetricVolume") or 0)
    except (TypeError, ValueError):
        return 0.0
    if all(dims):
        return round(dims[0] * dims[1] * dims[2] / 4000, 3)
    return round(volume * 250, 3)


def parse_cost(value):
    """NP amount text ('75.2', 75.2, '' or None) -> float, 0.0 if it cannot be read."""
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


def format_number(env, value, digits, strip=False):
    """A number as text in the language of env (decimal comma in Ukrainian, grouping).

    strip=True drops trailing zeros of the decimals ('0.012200' -> '0,0122', '30.00' -> '30').
    """
    text = formatLang(env, parse_cost(value), digits=digits)
    if strip and digits:
        point = env["res.lang"]._get_data(code=env.lang or "en_US").decimal_point
        if point and point in text:
            text = text.rstrip("0").rstrip(point)
    return text


def declared_cost(amount):
    """Cost (declared value) for NP: a whole number of hryvnia, rounded up, at least 1."""
    return max(1, math.ceil(round(amount or 0.0, 2)))


def snap_documents_weight(weight_kg, allowed=(0.1, 0.5, 1.0)):
    """Smallest weight NP accepts for documents that is not below weight_kg (the biggest if none)."""
    return next((w for w in sorted(allowed) if w >= weight_kg - 1e-9), max(allowed))


def _same_number(expected, actual, tolerance):
    try:
        return abs(float(expected) - float(actual)) <= tolerance
    except (TypeError, ValueError):
        return str(expected).strip() == str(actual).strip()


def _not_less(tolerance):
    """True when `actual` is not less than `expected` (numbers); text: equal."""
    def same(expected, actual):
        try:
            return float(actual) >= float(expected) - tolerance
        except (TypeError, ValueError):
            return str(expected).strip() == str(actual).strip()
    return same


def np_flag_is_false(value):
    """True only for an explicit "no" of NP: bool False or the text "false" / "0".

    Used for Edit of getStatusDocuments: the field is not in the Nova Poshta API docs, it was seen only on the real
    API (19.11.2026). A missing field (emulator), None or any other value is "unknown", not "no"."""
    if value is False:
        return True
    return isinstance(value, str) and value.strip().lower() in ("false", "0")


def expected_seats_amount(props):
    """SeatsAmount NP shows for the waybill of this request. 'Tires and wheels': every piece is a place
    (real API, 03.12.2026: 4 tires sent as one place, NP shows 4), so the sum of Amount of CargoDetails;
    else the SeatsAmount of the request."""
    if props.get("CargoType") == "TiresWheels" and props.get("CargoDetails"):
        total = 0
        for item in props["CargoDetails"]:
            try:
                total += int(float(str((item or {}).get("Amount") or 0).replace(",", ".")))
            except ValueError:
                return props.get("SeatsAmount")
        return str(total) if total else props.get("SeatsAmount")
    return props.get("SeatsAmount")


def is_plain_https_url(text):
    """True for 'https://host[:port]' (a trailing slash allowed): no path, query, fragment or login."""
    try:
        parts = urlsplit((text or "").strip())
        parts.port   # raises ValueError on a bad port
    except ValueError:
        return False
    return (parts.scheme == "https" and bool(parts.hostname) and "@" not in parts.netloc
            and parts.path in ("", "/") and not parts.query and not parts.fragment)


def backward_item(props, cargo_type="Money"):
    """The BackwardDeliveryData element of a request with this CargoType (Money: cash on delivery,
    Documents: return of documents), False without one. Never by position: the array may hold
    both."""
    for item in (props or {}).get("BackwardDeliveryData") or []:
        if (item or {}).get("CargoType") == cargo_type:
            return item or {}
    return False


def return_docs_item(payer, description):
    """BackwardDeliveryData element of the return of documents (see const.RETURN_DOCS_DESCRIPTION_KEY)."""
    return {"PayerType": payer or "Recipient", "CargoType": "Documents",
            const.RETURN_DOCS_DESCRIPTION_KEY: clean_description(
                description, const.RETURN_DOCS_DESCRIPTION_MAX_LEN)}


def waybill_row_diff(row, props):
    """Compare what NP shows for a waybill (getStatusDocuments row) with the request we sent.

    Returns {NP field: {"expected", "actual", "ok"}}. A field the answer does not have (or has
    empty) is skipped: the emulator and the real API may differ in what they return.
    """
    result = {}

    def check(name, expected, actual, same):
        if expected is None or actual is None or str(actual).strip() == "":
            return
        result[name] = {"expected": expected, "actual": actual, "ok": bool(same(expected, actual))}

    def number(tolerance):
        return lambda e, a: _same_number(e, a, tolerance)

    def text(e, a):
        return str(e).strip() == str(a).strip()

    def phone(e, a):
        return re.sub(r"\D", "", str(e))[-9:] == re.sub(r"\D", "", str(a))[-9:]

    # DocumentWeight is the billable weight: the bigger of the real and the volumetric weight (real API,
    # 19.11.2026). It is never less than the sent Weight, but may be more.
    check("DocumentWeight", props.get("Weight"), row.get("DocumentWeight"), _not_less(0.005))
    check("AnnouncedPrice", props.get("Cost"), row.get("AnnouncedPrice"), number(0.5))
    check("PayerType", props.get("PayerType"), row.get("PayerType"), text)
    check("PaymentMethod", props.get("PaymentMethod"), row.get("PaymentMethod"), text)
    check("SeatsAmount", expected_seats_amount(props), row.get("SeatsAmount"), number(0))
    check("PhoneRecipient", props.get("RecipientsPhone"), row.get("PhoneRecipient"), phone)
    cod = backward_item(props, "Money")
    # Return of documents alone: what NP shows in Redelivery / RedeliverySum is not known (no type field in
    # getStatusDocuments, Nova Poshta API docs): not compared, never a false mismatch.
    if cod or not backward_item(props, "Documents"):
        check("Redelivery", "1" if cod else "0", row.get("Redelivery"), number(0))
        check("RedeliverySum", (cod or {}).get("RedeliveryString", "0"), row.get("RedeliverySum"), number(0.5))
    return result


def clean_description(text, limit=const.DESCRIPTION_MAX_LEN):
    """The description as it goes to Nova Poshta: line breaks, tabs and repeated spaces (a pasted text
    may have them) become one space, no spaces around, at most `limit` characters."""
    return " ".join((text or "").split())[:limit].strip()


def goods_description(names, limit=const.DESCRIPTION_MAX_LEN):
    """Description of the waybill from the names of the goods: no empty names, no repeats (case and
    spaces around ignored, the first one stays), joined by ", ". Whole names only while they fit
    the limit (the first one that does not fit and all after it are left out); a first name longer than the limit is cut at its last space (hard cut without one).
    Empty string when there is no name."""
    seen, parts = set(), []
    for name in names:
        name = " ".join((name or "").split())
        key = name.casefold()
        if name and key not in seen:
            seen.add(key)
            parts.append(name)
    text = ""
    for name in parts:
        candidate = "%s, %s" % (text, name) if text else name
        if len(candidate) <= limit:
            text = candidate
            continue
        if not text:
            cut = name[:limit + 1]
            space = cut.rfind(" ")
            text = (name[:space] if space > 0 else name[:limit]).rstrip(" ,")
        break   # the names after one that does not fit are left out (the order stays)
    return text


def order_number_for_np(name):
    """(value, problem) for the order number sent in the waybill (InfoRegClientBarcodes).

    The value is sent as it is, never cut or rewritten: a name NP may refuse is not sent at all
    (value False) and `problem` says why. Limits are not confirmed on the real API.
    """
    value = (name or "").strip()
    if not value:
        return False, _("the order has no number")
    if len(value) > const.ORDER_NUMBER_MAX_LEN:
        return False, _("the number is longer than %s characters", const.ORDER_NUMBER_MAX_LEN)
    if "," in value:
        return False, _("the number contains a comma")
    if any(ord(c) < 32 or ord(c) == 127 for c in value):
        return False, _("the number contains control characters")
    return value, False


def cod_amount(props):
    """Cash on delivery amount text of a request (BackwardDeliveryData), False without it."""
    cod = backward_item(props, "Money")
    return (cod or {}).get("RedeliveryString") or ("?" if cod is not False else False)


def cod_row_matches(row, props):
    """True when NP shows the cash on delivery of the request: Redelivery 1 with the same
    RedeliverySum, or Redelivery 0 for a request without it (with the return of documents only:
    any Redelivery and a sum empty or 0). A missing or empty value is NOT
    a match here (unlike waybill_row_diff): cash on delivery must be confirmed, not assumed.
    """
    flag = str((row or {}).get("Redelivery") or "").strip()
    shown = str((row or {}).get("RedeliverySum") or "").strip()
    amount = cod_amount(props)
    if amount:
        return flag != "" and _same_number("1", flag, 0) and shown != "" and _same_number(amount, shown, 0.5)
    if backward_item(props, "Documents"):
        # the return of documents may set Redelivery: no money is a sum empty or 0, whatever the flag
        return flag != "" and (shown == "" or _same_number("0", shown, 0.5))
    return flag != "" and _same_number("0", flag, 0) and (shown == "" or _same_number("0", shown, 0.5))


# ---- automatic packing (one place) ----

_PACK_EPS = 1e-6


def package_group(package, prod_environment):
    """'own' (no carrier), 'np' (a loaded Nova Poshta box of this data mode: test / production),
    or False (a box of another carrier or of the other data mode)."""
    if not package:
        return False
    if package.package_carrier_type in ("none", False):
        return "own"
    if (package.package_carrier_type == "novaposhta"
            and bool(package.np_prod_environment) == bool(prod_environment)):
        return "np"
    return False


def dims_fit(item, box):
    """True when an item fits the box when it may be turned (sides compared from the biggest)."""
    return all(i <= b + _PACK_EPS for i, b in zip(sorted(item, reverse=True), sorted(box, reverse=True)))


def grid_count(item, box):
    """How many equal items fit the box in rows (one orientation for all of them, the best of 6).

    Conservative: a mixed orientation might fit more in some tight cases."""
    best = 0
    for a, b, c in set(itertools.permutations(item)):
        count = 1
        for side, limit in zip((a, b, c), box):
            count *= int(math.floor((limit + _PACK_EPS) / side))
        best = max(best, count)
    return best


# "39×29×7", "40x30x20", "12,5 х 15 х 8" in the name of a box
_DIMS_IN_NAME = re.compile(r"\d+(?:[.,]\d+)?\s*[xX×хХ*]\s*\d+")


def name_has_dims(name):
    """True when the name of a box already shows its dimensions (they are not repeated then)."""
    return bool(_DIMS_IN_NAME.search(name or ""))


def _volume(dims):
    return dims[0] * dims[1] * dims[2]


def pack_one_seat(items, boxes, priority, goods_weight=0.0, product_box_keys=(), postomat=False,
                  fill_limit=const.NP_PACK_FILL_LIMIT, weight_limit=0.0):
    """Choose one box for all the goods (plain values, no database).

    items: [{"key", "dims": (l, w, h) cm or None, "qty"}] ("Pack separately" is the business of pack_seats)
    boxes: [{"key", "group": 'own' / 'np', "dims": (l, w, h) cm, "base_weight", "max_weight",
             "auto": bool (marked for the automatic choice; missing = True)}]
           (weights in one unit, the same as goods_weight; max_weight 0 = no limit)
    priority: 'own_first' / 'np_first' / 'smallest'.
    product_box_keys: keys of the boxes set on the products of the order (the lower bound). They take
    part even when not marked for the automatic choice: the owner chose them for the product.

    A box fits when the goods take at most `fill_limit` of its volume, every item fits it
    (turning allowed) and the items of every line fit in rows (grid_count >= quantity).
    weight_limit: the most one place may weigh, goods and box (0 = no limit), same unit as goods_weight.
    """
    result = {"status": const.PACK_NO_LINES, "box": None, "from_product_box": False,
              "product_box": None, "product_box_too_small": False, "goods_volume": 0.0,
              "needed_volume": 0.0, "fill": 0.0, "largest": None, "problem_keys": []}
    if not items:
        return result
    no_dims = [it["key"] for it in items if not it["dims"]]
    if no_dims:
        return dict(result, status=const.PACK_NO_DIMS, problem_keys=no_dims)
    goods_volume = sum(_volume(it["dims"]) * it["qty"] for it in items)
    result.update(goods_volume=goods_volume, needed_volume=goods_volume / fill_limit)
    product_box_keys = set(product_box_keys)
    known = [b for b in boxes if all(d > 0 for d in b["dims"])
             and (b.get("auto", True) or b["key"] in product_box_keys)]
    if not known:
        return dict(result, status=const.PACK_NO_BOXES)

    def usable(box):
        weight = goods_weight + (box["base_weight"] or 0.0)
        if box["max_weight"] and weight > box["max_weight"] + _PACK_EPS:
            return False
        if weight_limit and weight > weight_limit + _PACK_EPS:
            return False
        return not postomat or dims_fit(box["dims"], const.POSTOMAT_MAX_DIMS_CM)

    def fits(box):
        if goods_volume > _volume(box["dims"]) * fill_limit + _PACK_EPS:
            return False
        return all(dims_fit(it["dims"], box["dims"])
                   and grid_count(it["dims"], box["dims"]) >= math.ceil(it["qty"] - _PACK_EPS)
                   for it in items)

    order = {id(b): n for n, b in enumerate(known)}

    def size_key(box):
        return (_volume(box["dims"]), box["base_weight"] or 0.0, order[id(box)])

    valid = [b for b in known if usable(b)]
    bound = 0.0
    product_boxes = [b for b in valid if b["key"] in product_box_keys]
    if product_boxes:
        product_box = max(product_boxes, key=lambda b: (_volume(b["dims"]), -order[id(b)]))
        result["product_box"] = product_box
        if fits(product_box):
            return dict(result, status=const.PACK_OK, box=product_box, from_product_box=True,
                        fill=goods_volume / _volume(product_box["dims"]))
        result["product_box_too_small"] = True
        bound = _volume(product_box["dims"])
    candidates = [b for b in valid if _volume(b["dims"]) >= bound - _PACK_EPS and fits(b)]
    groups = {"own_first": ("own", "np"), "np_first": ("np", "own")}.get(priority, (None,))
    for group in groups:
        found = [b for b in candidates if group is None or b["group"] == group]
        if found:
            box = min(found, key=size_key)
            return dict(result, status=const.PACK_OK, box=box, fill=goods_volume / _volume(box["dims"]))
    largest = max(valid or known, key=lambda b: (_volume(b["dims"]), -order[id(b)]))
    return dict(result, status=const.PACK_NO_FIT, largest=largest)


# ---- automatic packing (several places) ----

def pack_seats(items, boxes, priority, postomat=False, seat_weight_limit=0.0,
               max_seats=const.NP_MAX_SEATS, fill_limit=const.NP_PACK_FILL_LIMIT):
    """Split the goods into places of one waybill (plain values, no database).

    items: [{"key", "dims": (l, w, h) cm or None, "qty", "separate": bool ("Pack separately"),
             "unit_weight": weight of one item, "box_key": key of the box set on the product or None}]
    boxes, priority, postomat, fill_limit: as in pack_one_seat.
    seat_weight_limit: the most one place may weigh, goods and box (0 = no limit), unit of unit_weight.

    Every product "Pack separately" gets places of its own (all its items together; several places if
    they do not fit one). The other goods share places, as few as this greedy rule gives: items from the
    biggest one, an item goes to an open place while that place still passes the check of one place
    (pack_one_seat: 80 % of the volume, size with turning, rows, box weight limits, parcel locker
    boxes), else a new place is opened; the items of a line may be split (5 + 5 + 2). Every place then
    gets the box pack_one_seat chooses for its own goods (the boxes of its products are the lower bound).
    Places of the shared goods come first. A parcel locker takes one place only.

    Returns {"status", "reason", "seats", "needed_seats", "problem_keys", "largest", "goods_volume",
    "needed_volume", "product_box", "product_box_too_small"}; a place: {"box", "group", "from_product_box",
    "dims", "box_volume", "goods_volume", "fill", "goods_weight", "box_weight", "weight",
    "contents": [(key, qty)], "separate_key", "product_box", "product_box_too_small"}.
    """
    result = {"status": const.PACK_NO_LINES, "reason": None, "seats": [], "needed_seats": 0,
              "problem_keys": [], "largest": None, "goods_volume": 0.0, "needed_volume": 0.0,
              "product_box": None, "product_box_too_small": False}
    if not items:
        return result
    no_dims = [it["key"] for it in items if not it["dims"]]
    if no_dims:
        return dict(result, status=const.PACK_NO_DIMS, problem_keys=no_dims)
    goods_volume = sum(_volume(it["dims"]) * it["qty"] for it in items)
    result.update(goods_volume=goods_volume, needed_volume=goods_volume / fill_limit)
    by_key = {it["key"]: it for it in items}

    def weight_of(contents):
        return sum((by_key[k].get("unit_weight") or 0.0) * q for k, q in contents.items())

    def check(contents, weight_limit=seat_weight_limit):
        """pack_one_seat for the goods of one place, contents {key: qty}."""
        sub = [{"key": k, "dims": by_key[k]["dims"], "qty": q} for k, q in contents.items() if q > _PACK_EPS]
        box_keys = {by_key[k].get("box_key") for k in contents} - {None, False}
        return pack_one_seat(sub, boxes, priority, goods_weight=weight_of(contents), product_box_keys=box_keys,
                             postomat=postomat, fill_limit=fill_limit, weight_limit=weight_limit)

    def most(contents, key, left):
        """The biggest part of `left` items (whole items, the fraction only as the last part) that
        the place still holds; 0 when not even one."""
        steps = int(math.ceil(left - _PACK_EPS))

        def amount(i):
            return min(i + 1.0, left)

        def fits(i):
            trial = dict(contents)
            trial[key] = trial.get(key, 0.0) + amount(i)
            return check(trial)["status"] == const.PACK_OK

        lo, hi = -1, steps - 1          # lo: last index known to fit
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if fits(mid):
                lo = mid
            else:
                hi = mid - 1
        return amount(lo) if lo >= 0 else 0.0

    mixed = [it for it in items if not it["separate"]]
    groups = ([(None, mixed)] if mixed else []) + [(it["key"], [it]) for it in items if it["separate"]]
    placed = []      # [(separate_key, {key: qty})]
    for separate_key, group in groups:
        seats = []
        for it in sorted(group, key=lambda i: -_volume(i["dims"])):
            key, left = it["key"], it["qty"]
            for contents in seats:
                if left <= _PACK_EPS:
                    break
                part = most(contents, key, left)
                if part:
                    contents[key] = contents.get(key, 0.0) + part
                    left -= part
            while left > _PACK_EPS:
                if len(placed) + len(seats) >= max_seats:
                    return dict(result, status=const.PACK_NO_FIT, reason=const.PACK_REASON_TOO_MANY,
                                needed_seats=max_seats + 1)
                part = most({}, key, left)
                if not part:
                    one = {key: min(1.0, left)}
                    res = check(one)
                    if res["status"] == const.PACK_NO_BOXES:
                        return dict(result, status=const.PACK_NO_BOXES)
                    heavy = seat_weight_limit and check(one, weight_limit=0.0)["status"] == const.PACK_OK
                    return dict(result, status=const.PACK_NO_FIT, problem_keys=[key], largest=res["largest"],
                                reason=const.PACK_REASON_TOO_HEAVY if heavy else const.PACK_REASON_TOO_BIG)
                seats.append({key: part})
                left -= part
        placed += [(separate_key, contents) for contents in seats]

    if postomat and len(placed) > 1:
        return dict(result, status=const.PACK_MULTI_SEAT_POSTOMAT, needed_seats=len(placed))
    for separate_key, contents in placed:
        res = check(contents)
        box = res["box"]
        goods_weight = weight_of(contents)
        base_weight = box["base_weight"] or 0.0
        result["seats"].append({
            "box": box, "group": box["group"], "from_product_box": res["from_product_box"],
            "dims": box["dims"], "box_volume": _volume(box["dims"]), "goods_volume": res["goods_volume"],
            "fill": res["fill"], "goods_weight": round(goods_weight, 3), "box_weight": base_weight,
            "weight": round(goods_weight + base_weight, 3), "contents": list(contents.items()),
            "separate_key": separate_key, "product_box": res["product_box"],
            "product_box_too_small": res["product_box_too_small"]})
    if len(result["seats"]) == 1:
        seat = result["seats"][0]
        result.update(product_box=seat["product_box"], product_box_too_small=seat["product_box_too_small"])
    result.update(status=const.PACK_OK if len(placed) == 1 else const.PACK_OK_MULTI, needed_seats=len(placed))
    return result
