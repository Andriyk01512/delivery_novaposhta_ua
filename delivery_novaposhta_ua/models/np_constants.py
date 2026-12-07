"""Nova Poshta constants. The only place that holds API hosts and mode names."""

from odoo.tools.translate import LazyTranslate

_lt = LazyTranslate(__name__)

# prod_environment (standard field of delivery.carrier): False = emulator, True = production.
# The emulator is a third-party service (not Nova Poshta); its address is set in the delivery method
# (np_emulator_url), this is the default. The API and the labels of the test mode are under it.
EMULATOR_URL_DEFAULT = "https://novaposhta.dzyga.ua"
API_PATH = "/v2.0/json/"
URL_PROD = "https://api.novaposhta.ua" + API_PATH

# Codes of CargoType, four items as in the Nova Poshta account (window, delivery method, np.shipment.mixin).
CARGO_TYPES = [
    ("Parcel", "Parcels and cargo"),
    ("Documents", "Documents"),
    ("TiresWheels", "Tires and wheels"),
    ("Pallet", "Pallets"),
]
# Types with the table of places (several OptionsSeat).
CARGO_TYPES_SEATS = ("Parcel", "Pallet")
# Types whose description of the shipment is the name of the type (always in Ukrainian), not the goods.
CARGO_TYPES_NAMED = {"Documents": "Документи", "Pallet": "Палети", "TiresWheels": "Шини та диски"}
# Weights NP accepts for "Documents" (kg); any other weight is an API error.
DOCUMENTS_WEIGHTS = [("0.1", "0.1 kg"), ("0.5", "0.5 kg"), ("1", "1 kg")]
# NP minimum weight of a seat for every cargo type, kg.
MIN_WEIGHT_KG = 0.1
# The seat of these types never has packRef (no Nova Poshta packaging).
CARGO_TYPES_NO_PACK = ("Pallet", "TiresWheels")
# Types whose rules are not checked yet (a yellow hint in the window, nothing is blocked). 'Tires and
# wheels' is checked on the real API (creation 26.11.2026; update of quantity and kinds 03.12.2026).
CARGO_TYPES_UNCHECKED = ("Pallet",)
PAYER_TYPES = [
    ("Sender", "Sender"),
    ("Recipient", "Recipient"),
    ("ThirdPerson", "Third person"),
]
# Who pays the cash on delivery (money transfer) fee: BackwardDeliveryData.PayerType.
BACKWARD_PAYER_TYPES = [
    ("Sender", "Sender"),
    ("Recipient", "Recipient"),
]
# Return of documents (Зворотна доставка документів, 19.0.1.56.0): BackwardDeliveryData element
# {PayerType, CargoType: "Documents", <description key>: text}, next to the Money element of cash on
# delivery (Nova Poshta API docs). The portal example has "RedeliveryString": "" and
# does not say where the description of the NP account goes: RedeliveryString is confirmed on the real API
# (04.12.2026, the NP account shows it). Change it here only. No length limit in the documentation: 100 (decision of the owner).
RETURN_DOCS_DESCRIPTION_KEY = "RedeliveryString"
# Payer of the return of documents: own labels, translated "Відправник / Одержувач" (as the rest of the
# module, decision of the owner 04.12.2026).
RETURN_DOCS_PAYER_TYPES = [
    ("Sender", "Parcel sender"),
    ("Recipient", "Parcel recipient"),
]
RETURN_DOCS_DESCRIPTION_MAX_LEN = 100
# Send date of the waybill: from today up to today + 6 days. The API text allows 3 months, but the
# Nova Poshta account and the real API accept 6 days (confirmed live 15.11.2026).
SEND_DATE_MAX_DAYS = 6

# Recipient of the waybill: CounterpartyType of Counterparty.save. The value "Organization" is not
# listed on the NP page (Nova Poshta API docs), only in error texts: NOTES.
RECIPIENT_PERSON = "PrivatePerson"
RECIPIENT_ORG = "Organization"
RECIPIENT_TYPES = [
    (RECIPIENT_PERSON, "Private person"),
    (RECIPIENT_ORG, "Organization"),
]
# errorCodes of Counterparty.save Organization (Nova Poshta API docs):
# no organization with this code / the code is invalid; the organization is closed ("припинено").
ORG_NOT_FOUND_CODES = ("20000200164", "20000200231", "20000402599", "20000203566")
ORG_INACTIVE_CODES = ("20000204116",)

PAYMENT_METHODS = [
    ("Cash", "Cash"),
    ("NonCash", "Non-cash"),
]
LABEL_FORMATS = [
    ("pdf_100x100", "PDF 100x100 mm"),
    ("pdf_a4", "PDF A4"),
    ("zebra_100x100", "Zebra 100x100 mm"),
]

# Label (marking) printing. The key is a part of the URL path, so the URL is never logged
# or shown. NOT checked on the emulator nor on production (see development notes).
LABEL_HOST_PROD = "https://my.novaposhta.ua"
LABEL_PATHS = {
    "pdf_100x100": "/orders/printMarking100x100/orders[]/{number}/type/pdf/apiKey/{key}",
    "pdf_a4": "/orders/printMarking85x85/orders[]/{number}/type/pdf8/apiKey/{key}",
    "zebra_100x100": "/orders/printMarking100x100/orders[]/{number}/type/pdf/zebra/zebra/apiKey/{key}",
}

# Public tracking page (format given by the owner: .../tracking/<waybill number>).
TRACKING_URL = "https://novaposhta.ua/tracking/{number}"

# Parcel states shown in Odoo. NP StatusCode -> state: editable model np.status.map.
NP_STATES = [
    ("created", "Created"),
    ("in_transit", "In transit"),
    ("at_branch", "At the branch"),
    ("received", "Received"),
    ("refused", "Refused"),
    ("returning", "Returning"),
    ("returned", "Returned"),
    ("cancelled", "Cancelled"),
    ("not_found", "Number not found"),
    ("destroyed", "Destroyed"),
]
# No NP status code means "returned to the sender": "returned" is set only by hand
# (button "Goods returned"), never from a StatusCode.
# The waybill can be deleted in NP only while the parcel is not accepted (code 1 "created").
# To be confirmed on the live API (development notes).
NP_CANCELLABLE_STATES = (False, "created", "cancelled")

# Default 'Final' flag of a status code (final waybills are not polled any more).
NP_FINAL_STATES = ("received", "returned", "cancelled", "destroyed")
# Cash on delivery indicator of a waybill (only an indicator: invoices and payments are not touched).
NP_COD_STATES = [
    ("none", "No cash on delivery"),
    ("pending", "Expected"),
    ("transferred", "Transferred"),
    ("not_received", "Not received"),
]
# The money will not come: the parcel was refused, goes back, came back or was destroyed.
NP_COD_LOST_STATES = ("refused", "returning", "returned", "destroyed")
# The parcel did not reach the customer: banner and one to-do for the responsible user.
NP_ATTENTION_STATES = ("refused", "returning", "destroyed")
# "Goods returned" is possible (and the return transfer sets "returned") only in these states.
NP_RETURNABLE_STATES = ("refused", "returning")
ACTIVITY_TYPE_XMLID = "delivery_novaposhta_ua.mail_activity_type_np_attention"
# Codes of the linked waybill that mean "received" (9, 10, 11): shown as a hint, nothing is changed
# automatically (what the linked waybill is must still be checked on real data).
NP_LINKED_RECEIVED_CODES = ("9", "10", "11")
# With cash on delivery a received parcel is final only when the money transfer is paid out
# (code 11 "Грошовий переказ видано одержувачу"); codes 9, 10, 106 keep being polled.
NP_COD_DONE_CODE = "11"
# ir.config_parameter: a waybill whose status code has not changed for this many days is not
# polled any more (0 = no limit). The "Update status" button still works.
POLL_MAX_DAYS_PARAM = "delivery_novaposhta_ua.poll_max_days"
POLL_MAX_DAYS_DEFAULT = 60

# Waybills per TrackingDocument.getStatusDocuments request (NP limit 100, from the docs).
TRACKING_BATCH = 100

# HTTP timeouts in seconds: (connect, read).
HTTP_TIMEOUT = (5, 30)

# Delivery kind chosen in the order (where the parcel goes).
DELIVERY_KINDS = [
    ("warehouse", "Branch"),
    ("postomat", "Parcel locker"),
    ("address", "Address"),
]
# Class of a branch of the NP directory (found by np.warehouse._np_classify).
WAREHOUSE_KINDS = [
    ("branch", "Branch"),
    ("postomat", "Parcel locker"),
    ("other", "Other"),
]
# Words of the names of branch types (compared in lower case): a parcel locker / a branch.
POSTOMAT_WORDS = ("поштомат", "почтомат", "postomat", "postbox", "parcel locker")
BRANCH_WORDS = ("відділення", "отделение", "branch", "post office", "пункт")
# Words of the name of a branch type for cargo branches (live: "Вантажне(ий)", emulator: "Вантажне відділення").
CARGO_BRANCH_WORDS = ("вантаж", "грузов", "cargo")
# Class of the branch that fits a delivery kind of the order (address: no branch at all).
WAREHOUSE_KIND_OF_DELIVERY = {"warehouse": "branch", "postomat": "postomat"}
# Rules of a parcel locker (Nova Poshta API docs).
POSTOMAT_CARGO_TYPES = ("Parcel", "Documents")
POSTOMAT_MAX_COST = 29000        # UAH, declared value
POSTOMAT_MAX_WEIGHT = 20.0       # kg
POSTOMAT_MAX_DIMS_CM = (60.0, 40.0, 30.0)   # length, width, height
# Where the sender hands the parcel in (delivery method): a branch or a parcel locker.
SENDER_KINDS = [
    ("branch", "Branch"),
    ("postomat", "Parcel locker"),
]
# Rules of sending FROM a parcel locker (Nova Poshta API docs): the same
# cargo types, dimensions, weight and one place as a parcel locker of the recipient, but the declared
# value is up to 10000 UAH, and the dimensions of the place are required for 'Documents' too.
FROM_POSTOMAT_MAX_COST = 10000   # UAH, declared value
# Who provides the box.
PACKAGING_KINDS = [
    ("own", "Own box"),
    ("np", "Nova Poshta packaging"),
]
# Which boxes the automatic packing tries first (delivery.carrier.np_box_priority).
BOX_PRIORITIES = [
    ("own_first", "Own boxes first, then Nova Poshta boxes"),
    ("np_first", "Nova Poshta boxes first, then own boxes"),
    ("smallest", "The smallest of all (by volume)"),
]
# Automatic packing: the goods may take at most this part of the volume of a box (not a setting).
NP_PACK_FILL_LIMIT = 0.8
# Statuses of the automatic packing (sale.order._np_pack_order).
PACK_OK = "ok"                      # one place
PACK_OK_MULTI = "ok_multi"          # two places or more
PACK_NO_LINES = "no_lines"
PACK_NO_DIMS = "no_dims"
PACK_MULTI_SEAT_POSTOMAT = "multi_seat_postomat"   # a parcel locker takes one place only
PACK_NO_FIT = "no_fit"
PACK_NO_BOXES = "no_boxes"
PACK_STATUSES = [
    (PACK_OK, "Box chosen"),
    (PACK_OK_MULTI, "Places chosen"),
    (PACK_NO_LINES, "No goods"),
    (PACK_NO_DIMS, "No dimensions"),
    (PACK_MULTI_SEAT_POSTOMAT, "Several places for a parcel locker"),
    (PACK_NO_FIT, "No box fits"),
    (PACK_NO_BOXES, "No boxes"),
]
# Why PACK_NO_FIT: one item is bigger than any box / heavier than a place may be / too many places.
PACK_REASON_TOO_BIG = "item_too_big"
PACK_REASON_TOO_HEAVY = "item_too_heavy"
PACK_REASON_TOO_MANY = "too_many_seats"
# Safety limit of the places of one order for the automatic packing. The Nova Poshta documentation
# (the Nova Poshta API docs) gives no maximum of SeatsAmount: this is our own limit, not a rule of NP.
NP_MAX_SEATS = 10

# 'Change waybill' (19.0.1.52.0): the status of the waybill is asked again when the window opens if it
# was updated longer ago than this (a label printed in the Nova Poshta account blocks the change).
STATUS_FRESH_MINUTES = 5

# errorCodes of a refused InternetDocument.update and the text shown for them
# (Nova Poshta API docs). The page has no code for "the declared value is less
# than the cash on delivery" and no general "the status does not allow it": the window checks the
# declared value itself before sending.
UPDATE_ERROR_CODES = {
    "20000200154": _lt("The label is printed. Nova Poshta does not allow changing the waybill after printing."),
    "20000203941": _lt("The parcel is already in the parcel locker: Nova Poshta does not allow changing the waybill."),
    "20000204044": _lt("The waybill is marked as deleted in Nova Poshta: it cannot be changed."),
    "20002102170": _lt("The waybill is already deleted in Nova Poshta: it cannot be changed."),
    "20000204059": _lt("The waybill has the service 'Light return': Nova Poshta does not allow changing it."),
    "20000200831": _lt("The waybill is already paid: Nova Poshta does not allow changing the amount."),
    "20000201069": _lt("Nova Poshta did not find the waybill."),
    "20000200205": _lt("Nova Poshta did not find the waybill."),
    "20000200206": _lt("The waybill belongs to another Nova Poshta account (the API key of the delivery method)."),
    "20000300415": _lt("Nova Poshta did not find the waybill."),
    "20000300416": _lt("The waybill belongs to another Nova Poshta account (the API key of the delivery method)."),
    "20000301006": _lt("Nova Poshta found no changes in the waybill."),
    "20000203297": _lt("The declared value of a parcel locker shipment cannot be more than 10 000 UAH."),
    "20000204015": _lt("The cash on delivery of a parcel locker shipment cannot be more than 10 000 UAH."),
    "20000202403": _lt("The declared value is too high for the recipient branch."),
    "20000203726": _lt("The declared value is too high for the recipient branch."),
    "20000203727": _lt("The declared value is too high for the sender branch."),
    "20000200074": _lt("The cash on delivery amount is too high."),
    "20000200078": _lt("Cash on delivery is not available in the recipient city."),
    "20000200080": _lt("The cash on delivery amount cannot be less than 1 UAH."),
    "20000200070": _lt("The cash on delivery data of the waybill is not valid."),
}
# Of these, the codes after which the waybill is never sent to update again (np_edit_blocked).
UPDATE_BLOCKING_CODES = ("20000200154", "20000203941", "20000204044", "20002102170", "20000204059")

# InternetDocument.update needs all of these (Nova Poshta API docs);
# the stored request of the waybill must have them to be editable.
UPDATE_REQUIRED = (
    "PayerType", "PaymentMethod", "CargoType", "Weight", "ServiceType", "SeatsAmount", "Description",
    "Cost", "CitySender", "Sender", "SenderAddress", "ContactSender", "SendersPhone",
    "CityRecipient", "Recipient", "RecipientAddress", "ContactRecipient", "RecipientsPhone",
)
# Keys of the request the "Update shipping cost" window builds again from its values (same code as
# InternetDocument.save); a key the new request does not have is removed (branch <-> address,
# cash on delivery off). Everything else stays as stored. The update page of NP
# does not list BackwardDeliveryData and OptionsSeat: sent anyway.
# OptionsSeat with several places (+ SeatsAmount, Weight) is confirmed on the real API (19.11.2026);
# the others are NOT CONFIRMED there (manual checks on the live API).
# 19.0.1.53.0: CargoDetails ('Tires and wheels'; the update page does not list it, removed on tires ->
# parcel) and the sender point (CitySender, SenderAddress) - checked on the real API 03.12.2026 (quantity and
# kinds of tires; another branch of the sender); NOT CONFIRMED: tires <-> parcel, another city, a parcel
# locker of the sender. Sender, ContactSender and SendersPhone always stay as stored.
UPDATE_WINDOW_KEYS = (
    "CityRecipient", "ServiceType", "Weight", "Cost", "CargoType", "SeatsAmount", "OptionsSeat",
    "RecipientsPhone", "PayerType", "RecipientAddress", "BackwardDeliveryData", "CargoDetails",
    "CitySender", "SenderAddress",
)
# Address.save: Note (comment to the address) is up to 40 characters (Nova Poshta API docs).
ADDRESS_NOTE_MAX_LEN = 40
# RecipientAddress of a request built only to compare (no network): the address changed and its Ref
# is made by Address.save just before the update is sent. Never sent to NP.
PENDING_ADDRESS = "pending-address"


# Order number in the waybill (InfoRegClientBarcodes of InternetDocument.save/update).
# NOT CONFIRMED on the real API: neither the field nor its length limit is on the pages of
# the Nova Poshta API docs (see development notes, "Questions for the live API").
ORDER_NUMBER_KEY = "InfoRegClientBarcodes"
ORDER_NUMBER_MAX_LEN = 36

# Description of the waybill (InternetDocument.save/update). The NP pages (the Nova Poshta API docs) say string[36],
# the emulator accepted 150 characters, the real API accepted 100 and the cabinet showed them all
# (checked by the owner 15.11.2026): our limit is 100.
DESCRIPTION_MAX_LEN = 100
