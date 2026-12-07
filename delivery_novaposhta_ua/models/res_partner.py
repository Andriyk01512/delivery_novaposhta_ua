import re

from odoo import api, fields, models, _
from odoo.exceptions import ValidationError

from . import np_constants as const
from . import np_utils


def _norm(text):
    """Text for comparing: no extra spaces, no case."""
    return re.sub(r"\s+", " ", text or "").strip().casefold()


class NpPartnerContact(models.Model):
    """A recipient saved for a customer (the delivery address of an order): name and phone.

    The top row (the smallest sequence) is the default one.
    """
    _name = "np.partner.contact"
    _description = "Nova Poshta contact of a customer"
    _order = "sequence, id"
    # No 'name' field: without this the search by text (the 'Search More...' dialog of 'From saved')
    # would match every row.
    _rec_names_search = ["last_name", "first_name", "middle_name", "phone", "edrpou", "org_name"]

    partner_id = fields.Many2one("res.partner", string="Customer", required=True, ondelete="cascade", index=True)
    sequence = fields.Integer(default=10)
    last_name = fields.Char(string="Last name", required=True)
    first_name = fields.Char(string="First name", required=True)
    middle_name = fields.Char(string="Middle name")
    # Optional. Only for the customer card (autofill); not in the duplicate key, not sent to NP.
    email = fields.Char(string="Email")
    # '+38' is put in a new row in advance (the manager types the 10 digits); a pasted number with spaces,
    # brackets or hyphens is stored as +380XXXXXXXXX (_np_normalize_vals), no input limit (19.0.1.59.0).
    phone = fields.Char(string="Phone", required=True, default=np_utils.PHONE_PREFIX, help="Format +380XXXXXXXXX")
    # A private person, or the contact person of an organization with this EDRPOU / RNOKPP code.
    # Rows saved before 19.0.1.51.0 get the default (a private person).
    recipient_type = fields.Selection(const.RECIPIENT_TYPES, string="Recipient type",
                                      default=const.RECIPIENT_PERSON)
    edrpou = fields.Char(string="EDRPOU / RNOKPP code", help="8 digits (EDRPOU) or 10 (RNOKPP).")
    # The name Nova Poshta gave for the code (written after a waybill); only shown.
    org_name = fields.Char(string="Company name")
    # Filled in by hand. The module does not read or write them (a Ref belongs to one NP account).
    np_counterparty_ref = fields.Char(string="Counterparty Ref (NP)")
    np_contact_ref = fields.Char(string="Contact person Ref (NP)")

    def _np_org_book(self):
        """True for a row of a company's list (the customer, its commercial partner, is a company): every
        such row is a contact person of that organization, whatever its stored type (rows saved before
        19.0.1.51.0 or typed in the card); the code is the 'Tax ID' of the company."""
        self.ensure_one()
        return bool(self.partner_id.commercial_partner_id.is_company)

    @api.depends("last_name", "first_name", "middle_name", "phone", "recipient_type", "edrpou", "org_name",
                 "partner_id.commercial_partner_id.is_company")
    def _compute_display_name(self):
        for rec in self:
            names = " ".join(n for n in (rec.last_name, rec.first_name, rec.middle_name) if n)
            text = ", ".join(p for p in (names, rec.phone) if p)
            # a company's list holds only its contact persons: name and phone are enough
            if rec.recipient_type == const.RECIPIENT_ORG and not rec._np_org_book():
                org = ("%s (%s)" % (rec.org_name, rec.edrpou) if rec.org_name
                       else _("Organization %s", rec.edrpou or ""))
                text = "%s — %s" % (org, text)
            rec.display_name = text

    @api.constrains("recipient_type", "edrpou")
    def _check_edrpou(self):
        for rec in self:
            if rec.recipient_type != const.RECIPIENT_ORG:
                continue
            # a company's row may have no code of its own (the code is the 'Tax ID' of the company)
            if not (rec.edrpou or "").strip() and rec._np_org_book():
                continue
            if not np_utils.normalize_edrpou(rec.edrpou):
                raise ValidationError(_(
                    "The contact person of an organization needs its code: 8 digits (EDRPOU) or 10 (RNOKPP) "
                    "with a right check digit."))

    @api.constrains("phone")
    def _check_phone(self):
        for rec in self:
            if not np_utils.normalize_phone(rec.phone):
                raise ValidationError(_("Phone must have the format +380XXXXXXXXX (10 digits after +38)."))

    @api.model
    def _np_normalize_vals(self, vals):
        if vals.get("phone"):
            # a wrong phone is refused here; a valid one is stored as +380XXXXXXXXX
            if not np_utils.normalize_phone(vals["phone"]) and not np_utils.phone_is_empty(vals["phone"]):
                raise ValidationError(_("Phone must have the format +380XXXXXXXXX (10 digits after +38)."))
            vals["phone"] = np_utils.normalize_phone(vals["phone"]) or vals["phone"]
        if vals.get("email"):
            vals["email"] = vals["email"].strip() or False
        if vals.get("edrpou"):
            vals["edrpou"] = np_utils.edrpou_digits(vals["edrpou"]) or vals["edrpou"].strip()
        if vals.get("recipient_type") == const.RECIPIENT_PERSON:
            vals["edrpou"] = False   # a private person has no code
        return vals

    @api.model_create_multi
    def create(self, vals_list):
        return super().create([self._np_normalize_vals(vals) for vals in vals_list])

    def write(self, vals):
        return super().write(self._np_normalize_vals(vals))

    def _np_key(self):
        """What makes a contact 'the same': type and code, full name and phone. In a company's list only
        the name and the phone (all its rows are contact persons of the company)."""
        self.ensure_one()
        names = (_norm(self.last_name), _norm(self.first_name), _norm(self.middle_name),
                 np_utils.normalize_phone(self.phone) or _norm(self.phone))
        if self._np_org_book():
            return ("company",) + names
        org = self.recipient_type == const.RECIPIENT_ORG
        return (const.RECIPIENT_ORG if org else const.RECIPIENT_PERSON, (self.edrpou or "") if org else "") + names


class NpPartnerAddress(models.Model):
    """A delivery address saved for a customer: a branch, a parcel locker or a street address.

    The top row (the smallest sequence) is the default one.
    """
    _name = "np.partner.address"
    _description = "Nova Poshta address of a customer"
    _order = "sequence, id"
    # No 'name' field: without this the search by text (the 'Search More...' dialog of 'From saved')
    # would match every row.
    _rec_names_search = ["city_id.name", "street_id.name", "warehouse_id.name", "warehouse_id.number"]

    partner_id = fields.Many2one("res.partner", string="Customer", required=True, ondelete="cascade", index=True)
    sequence = fields.Integer(default=10)
    kind = fields.Selection(const.DELIVERY_KINDS, string="Type", required=True, default="warehouse")
    # The NP directory is a cache: when a city or a branch is deleted there, the saved address is
    # deleted too (an order loses the value then, its fields are 'set null'; a saved row without
    # a city or a branch would be invalid).
    city_id = fields.Many2one("np.city", string="City", required=True, ondelete="cascade", index=True)
    warehouse_id = fields.Many2one(
        "np.warehouse", string="Branch / parcel locker", ondelete="cascade",
        domain="[('city_id', '=', city_id)]")
    warehouse_ref = fields.Char(string="Branch Ref (NP)", related="warehouse_id.ref")
    # The street of the NP directory (Address.getStreet).
    street_id = fields.Many2one(
        "np.street", string="Street", ondelete="cascade", domain="[('city_id', '=', city_id)]")
    house = fields.Char(string="House")
    flat = fields.Char(string="Apartment")
    note = fields.Char(string="Address comment", size=const.ADDRESS_NOTE_MAX_LEN,
                       help="Floor, intercom and the like (up to 40 characters).")
    # Cities (and branches) of the emulator and of the production API have different Refs:
    # a customer's address belongs to one of them.
    prod_environment = fields.Boolean(
        string="Production data", related="city_id.prod_environment", store=True, index=True)
    # The same value for the list: test (emulator) or production
    np_mode = fields.Selection(
        [("test", "Test"), ("prod", "Production")], string="Mode", compute="_compute_np_mode")

    @api.depends("prod_environment")
    def _compute_np_mode(self):
        for rec in self:
            rec.np_mode = "prod" if rec.prod_environment else "test"

    @api.depends("kind", "city_id", "warehouse_id", "street_id", "house", "flat")
    def _compute_display_name(self):
        for rec in self:
            if rec.kind == "address":
                place = ", ".join(p for p in (rec.street_id.display_name,
                                              rec.house and _("h. %s", rec.house),
                                              rec.flat and _("apt. %s", rec.flat)) if p)
            else:
                place = rec.warehouse_id.display_name or ""
            rec.display_name = ", ".join(p for p in (rec.city_id.display_name, place) if p)

    @api.constrains("kind", "warehouse_id", "street_id", "house", "city_id")
    def _check_place(self):
        for rec in self:
            if rec.kind == "address":
                if not (rec.street_id and _norm(rec.house)):
                    raise ValidationError(_("An address needs a street of the Nova Poshta directory and a house."))
                if rec.street_id.city_id != rec.city_id:
                    raise ValidationError(_("The street is not in the chosen city."))
            else:
                if not rec.warehouse_id:
                    raise ValidationError(_("Choose the branch or the parcel locker."))
                if rec.warehouse_id.city_id != rec.city_id:
                    raise ValidationError(_("The branch is not in the chosen city."))

    @api.onchange("city_id")
    def _onchange_city_id(self):
        if self.warehouse_id.city_id != self.city_id:
            self.warehouse_id = False
        if self.street_id.city_id != self.city_id:
            self.street_id = False

    @api.onchange("kind")
    def _onchange_kind(self):
        wanted = const.WAREHOUSE_KIND_OF_DELIVERY.get(self.kind)
        if self.kind == "address" or (wanted and self.warehouse_id and self.warehouse_id.kind != wanted):
            self.warehouse_id = False

    def _np_key(self):
        """What makes an address 'the same': a branch or a parcel locker = city + branch (its Ref is
        unique), a street address = city + street of the directory + house + apartment + comment."""
        self.ensure_one()
        if self.kind == "address":
            return ("address", self.city_id.id, self.street_id.id, _norm(self.house), _norm(self.flat), _norm(self.note))
        return ("warehouse", self.city_id.id, self.warehouse_id.id)


class ResPartner(models.Model):
    _name = "res.partner"
    _inherit = ["res.partner", "np.hints.mixin"]

    np_contact_ids = fields.One2many("np.partner.contact", "partner_id", string="NP contacts")
    np_address_ids = fields.One2many("np.partner.address", "partner_id", string="NP addresses")
    # Only for the tab: the delivery method whose key and mode the city / branch search of the rows
    # uses (context np_carrier_id, as in the delivery window). Not stored, rows are not changed by it.
    np_search_carrier_id = fields.Many2one(
        "delivery.carrier", string="Search via", compute="_compute_np_search_carrier", readonly=False,
        domain="[('delivery_type', '=', 'novaposhta')]")
    np_carrier_count = fields.Integer(string="NP delivery methods", compute="_compute_np_search_carrier")

    def _compute_np_search_carrier(self):
        carriers = self.env["delivery.carrier"].search([("delivery_type", "=", "novaposhta")], order="id")
        for partner in self:
            partner.np_search_carrier_id = carriers[:1]
            partner.np_carrier_count = len(carriers)

    @api.onchange("np_contact_ids")
    def _onchange_np_contact_ids(self):
        """Fill the EMPTY name / phone / email of a person from the top NP contact (form only).

        Never overwrites a filled field; programmatic create / write do not come here.
        """
        for partner in self:
            for field, value in partner._np_autofill_vals().items():
                partner[field] = value

    def _np_autofill_vals(self):
        """{field: value} for the empty fields of this person card, from the top NP contact."""
        self.ensure_one()
        if self.company_type != "person" or not self.np_contact_ids:
            return {}
        # the stored order (sequence, id); rows not saved yet (no id) go last among equal ones
        top = self.np_contact_ids.sorted(lambda c: (c.sequence, c.id or float("inf")))[0]
        vals = {}
        name = " ".join(p for p in (
            re.sub(r"\s+", " ", n or "").strip()
            for n in (top.last_name, top.first_name, top.middle_name)) if p)
        if name and not (self.name or "").strip():
            vals["name"] = name
        phone = np_utils.normalize_phone(top.phone)
        if phone and not (self.phone or "").strip():
            vals["phone"] = phone
        email = (top.email or "").strip()
        if email and not (self.email or "").strip():
            vals["email"] = email
        return vals

    def _np_remember_delivery(self, contact=None, address=None):
        """Find or save the recipient and the delivery address of this customer (one place for the
        'Add shipping' window and, later, for the website).

        `contact`: dict last_name, first_name, middle_name, phone.
        `address`: dict kind, city_id, warehouse_id, street_id, house, flat, note (ids or records).

        Every block is checked on its own. A block that is already saved changes nothing (not even
        the order of the rows). A new one is put on top, so it becomes the default. An incomplete
        block (no name, a phone that is not +380XXXXXXXXX, no city, no branch / street + house) is
        skipped. Returns {'contact': record or empty, 'address': record or empty}.
        """
        self.ensure_one()
        return {
            "contact": self._np_remember(
                "np.partner.contact", "np_contact_ids", self._np_contact_vals(contact)),
            "address": self._np_remember(
                "np.partner.address", "np_address_ids", self._np_address_vals(address)),
        }

    def _np_find_delivery(self, contact=None, address=None):
        """The saved rows equal to these values (same rules as _np_remember_delivery), nothing is
        created. Returns {'contact': record or empty, 'address': record or empty}."""
        self.ensure_one()
        return {
            "contact": self._np_find("np.partner.contact", self._np_contact_vals(contact)),
            "address": self._np_find("np.partner.address", self._np_address_vals(address)),
        }

    def _np_remember_org_name(self, code, name):
        """The name Nova Poshta gave for an organization code: shown in the saved contacts of this code."""
        self.ensure_one()
        if not (code and name):
            return
        rows = self.env["np.partner.contact"].search([
            ("partner_id", "=", self.id), ("recipient_type", "=", const.RECIPIENT_ORG), ("edrpou", "=", code),
            ("org_name", "!=", name)])
        rows.write({"org_name": name})

    def _np_find(self, model, vals, rows=None):
        Model = self.env[model]
        if not vals:
            return Model
        key = Model.new(dict(vals, partner_id=self.id))._np_key()
        # searched, not read from the cached list: the order must be the stored one
        if rows is None:
            rows = Model.search([("partner_id", "=", self.id)])
        for rec in rows:   # the first match is the one nearest to the top
            if rec._np_key() == key:
                return rec
        return Model

    def _np_remember(self, model, field, vals):
        Model = self.env[model]
        if not vals:
            return Model
        rows = Model.search([("partner_id", "=", self.id)])
        found = self._np_find(model, vals, rows)
        if found:
            return found
        top = min(rows.mapped("sequence"), default=11)
        rec = Model.create(dict(vals, partner_id=self.id, sequence=top - 1))
        self.invalidate_recordset([field])   # the list is now in a different order
        return rec

    def _np_contact_vals(self, contact):
        """`contact`: dict last_name, first_name, middle_name, phone and, for an organization,
        recipient_type and edrpou. An organization without a valid code is not saved, except in the list of
        a company (`self`): there every row is a contact person of the company (type 'Organization', the
        code typed in the window when it is valid, else none: the 'Tax ID' of the company counts)."""
        contact = contact or {}
        last = re.sub(r"\s+", " ", contact.get("last_name") or "").strip()
        first = re.sub(r"\s+", " ", contact.get("first_name") or "").strip()
        middle = re.sub(r"\s+", " ", contact.get("middle_name") or "").strip()
        phone = np_utils.normalize_phone(contact.get("phone"))
        if not (last and first and phone):
            return {}
        vals = {"last_name": last, "first_name": first, "middle_name": middle or False, "phone": phone,
                "recipient_type": const.RECIPIENT_PERSON, "edrpou": False}
        if len(self) == 1 and self.commercial_partner_id.is_company:
            vals.update(recipient_type=const.RECIPIENT_ORG,
                        edrpou=np_utils.normalize_edrpou(contact.get("edrpou")) or False)
            return vals
        if contact.get("recipient_type") == const.RECIPIENT_ORG:
            code = np_utils.normalize_edrpou(contact.get("edrpou"))
            if not code:
                return {}
            vals.update(recipient_type=const.RECIPIENT_ORG, edrpou=code)
        return vals

    @api.model
    def _np_address_vals(self, address):
        address = address or {}
        city = self._np_record("np.city", address.get("city_id"))
        kind = address.get("kind")
        if not city or kind not in dict(const.DELIVERY_KINDS):
            return {}
        if kind == "address":
            street = self._np_record("np.street", address.get("street_id"))
            house = re.sub(r"\s+", " ", address.get("house") or "").strip()
            flat = re.sub(r"\s+", " ", address.get("flat") or "").strip()
            note = re.sub(r"\s+", " ", address.get("note") or "").strip()
            if not (street and house) or street.city_id != city:
                return {}
            return {"kind": kind, "city_id": city.id, "street_id": street.id, "house": house,
                    "flat": flat or False, "note": note[:const.ADDRESS_NOTE_MAX_LEN] or False}
        warehouse = self._np_record("np.warehouse", address.get("warehouse_id"))
        if not warehouse or warehouse.city_id != city:
            return {}
        return {"kind": kind, "city_id": city.id, "warehouse_id": warehouse.id}

    @api.model
    def _np_record(self, model, value):
        records = self.env[model]
        if isinstance(value, models.BaseModel):
            return value[:1]
        return records.browse(value).exists() if isinstance(value, int) and value else records
