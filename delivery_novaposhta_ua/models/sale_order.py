from datetime import datetime

from odoo import Command, api, fields, models, _
from odoo.exceptions import UserError, ValidationError
from odoo.tools.misc import formatLang

from . import np_constants as const
from . import np_utils

# Order fields that the "Add shipping method" wizard mirrors (same names on both models).
NP_ORDER_FIELDS = (
    "np_delivery_kind", "np_city_id", "np_warehouse_id",
    "np_street_id", "np_house", "np_flat", "np_address_note",
    "np_recipient_last_name", "np_recipient_first_name", "np_recipient_middle_name",
    "np_recipient_phone", "np_recipient_type", "np_recipient_edrpou",
    "np_packaging_kind", "np_package_type_id",
    "np_length_cm", "np_width_cm", "np_height_cm",
    "np_goods_weight", "np_box_weight", "np_total_weight", "np_volume",
    "np_cod", "np_cod_amount",
    "np_payer_type", "np_backward_payer_type",
    "np_return_docs", "np_return_docs_description", "np_return_docs_payer",
    "np_cargo_type", "np_declared_value",
    "np_sender_warehouse_id",
)

class NpShipmentMixin(models.AbstractModel):
    """Nova Poshta shipment data, shared by sale.order and the delivery wizard."""
    _name = "np.shipment.mixin"
    _inherit = ["np.hints.mixin"]
    _description = "Nova Poshta shipment data"

    # Address and recipient are not copied with an order: a duplicate takes the customer's saved ones.
    np_delivery_kind = fields.Selection(const.DELIVERY_KINDS, string="NP delivery type", copy=False)
    np_cargo_type = fields.Selection(const.CARGO_TYPES, string="Cargo type")
    np_declared_value = fields.Float(
        string="Declared value", digits="Product Price",
        help="Order currency. Empty: the rule of the delivery method is used.")
    # Where the parcel is handed in, when it is not the point of the delivery method (empty: that point).
    np_sender_warehouse_id = fields.Many2one(
        "np.warehouse", string="Sender point", copy=False,
        help="Branch or parcel locker where the parcel is handed in. Empty: the point of the delivery method.")
    np_city_id = fields.Many2one("np.city", string="NP city", copy=False)
    np_warehouse_id = fields.Many2one(
        "np.warehouse", string="NP branch / parcel locker", copy=False,
        domain="[('city_id', '=', np_city_id)]")
    # The street is chosen from the NP directory (Address.getStreet); its Ref goes to Address.save.
    np_street_id = fields.Many2one(
        "np.street", string="Street", copy=False, domain="[('city_id', '=', np_city_id)]")
    np_house = fields.Char(string="House", copy=False)
    np_flat = fields.Char(string="Apartment", copy=False)
    np_address_note = fields.Char(
        string="Address comment", size=const.ADDRESS_NOTE_MAX_LEN, copy=False,
        help="Floor, intercom and the like. Sent to Nova Poshta with the address (up to 40 characters).")
    np_recipient_last_name = fields.Char(string="Recipient last name", copy=False)
    np_recipient_first_name = fields.Char(string="Recipient first name", copy=False)
    np_recipient_middle_name = fields.Char(string="Recipient middle name", copy=False)
    np_recipient_phone = fields.Char(string="Recipient phone", help="Format +380XXXXXXXXX", copy=False)
    # A private person or an organization (Counterparty.save Organization with the code; the name fields
    # above are then its contact person). Empty: a private person (orders saved before 19.0.1.51.0).
    np_recipient_type = fields.Selection(const.RECIPIENT_TYPES, string="Recipient type", copy=False)
    np_recipient_edrpou = fields.Char(string="EDRPOU / RNOKPP code", copy=False,
                                      help="8 digits (EDRPOU) or 10 (RNOKPP).")
    np_packaging_kind = fields.Selection(const.PACKAGING_KINDS, string="Packaging")
    np_package_type_id = fields.Many2one("stock.package.type", string="Box")
    # Box dimensions of the place, always in centimeters (the database unit of the package types is
    # millimeters or feet). 'Own box': typed by hand or taken from the box; 'Nova Poshta packaging': the box.
    np_length_cm = fields.Float(string="Length, cm", digits=(16, 1))
    np_width_cm = fields.Float(string="Width, cm", digits=(16, 1))
    np_height_cm = fields.Float(string="Height, cm", digits=(16, 1))
    np_goods_weight = fields.Float(string="Goods weight")
    np_box_weight = fields.Float(string="Box weight")
    np_total_weight = fields.Float(string="Total weight")
    np_volume = fields.Float(string="Volume, m³", digits=(16, 4))
    np_cod = fields.Boolean(string="Cash on delivery")
    np_cod_amount = fields.Float(string="COD amount", digits="Product Price")
    # Payers the price was calculated with; the waybill uses the same ones.
    np_payer_type = fields.Selection(const.PAYER_TYPES, string="Delivery payer")
    np_backward_payer_type = fields.Selection(const.BACKWARD_PAYER_TYPES, string="COD fee payer")
    # Return of documents (BackwardDeliveryData CargoType Documents, 19.0.1.56.0): the documents go back
    # to the sender; only the first waybill of the order has it (delivery.carrier._np_document_props).
    np_return_docs = fields.Boolean(
        string="Return delivery of documents",
        help="Nova Poshta returns the documents to the sender. Collecting them is not required to hand "
             "the parcel to the recipient.")
    np_return_docs_description = fields.Char(string="Documents description",
                                             size=const.RETURN_DOCS_DESCRIPTION_MAX_LEN)
    np_return_docs_payer = fields.Selection(const.RETURN_DOCS_PAYER_TYPES, string="Return delivery payer")
    # Waybill block: used when the waybill is created (empty = by default: goods, the payment form
    # of the delivery method, the day the waybill is created).
    np_doc_description = fields.Char(string="Description", size=const.DESCRIPTION_MAX_LEN)
    # The description was changed by hand: it is not built again from the goods of the places.
    np_doc_description_manual = fields.Boolean(string="Description changed by hand")
    np_doc_payment_method = fields.Selection(const.PAYMENT_METHODS, string="Payment form")
    np_doc_send_date = fields.Date(
        string="Send date",
        help="Empty: the day the waybill is created. A date already in the past is replaced by today.")

    @api.constrains("np_declared_value")
    def _check_np_declared_value(self):
        if any(rec.np_declared_value < 0 for rec in self):
            raise ValidationError(_("Declared value cannot be negative."))

    @api.constrains("np_recipient_type", "np_recipient_edrpou")
    def _check_np_recipient_edrpou(self):
        for rec in self:
            error = rec._np_recipient_code_error()
            if error:
                raise ValidationError(error)

    def _np_is_org(self):
        self.ensure_one()
        return self.np_recipient_type == const.RECIPIENT_ORG

    def _np_recipient_code_error(self):
        """Why the typed EDRPOU / RNOKPP code is wrong (format, check digit), else False. Only for an
        organization; an empty code is not an error here (the required fields say it). No network."""
        self.ensure_one()
        code = (self.np_recipient_edrpou or "").strip()
        if not self._np_is_org() or not code:
            return False
        digits = np_utils.edrpou_digits(code)
        if not digits:
            return _("The code must have 8 digits (EDRPOU) or 10 (RNOKPP).")
        if not np_utils.edrpou_check_digit_ok(digits):
            return _("The code %s has a wrong check digit. Check the code.", digits)
        return False

    def _np_check_recipient_code(self):
        """Clear messages for the code of an organization typed in the window: empty or wrong."""
        self.ensure_one()
        if not self._np_is_org():
            return
        if not (self.np_recipient_edrpou or "").strip():
            raise UserError(_("Enter the EDRPOU / RNOKPP code of the recipient organization."))
        error = self._np_recipient_code_error()
        if error:
            raise UserError(error)

    def _np_recipient_full_name(self):
        """Full name of the recipient (of the contact person of an organization)."""
        self.ensure_one()
        return " ".join(n for n in (self.np_recipient_last_name, self.np_recipient_first_name,
                                    self.np_recipient_middle_name) if n)

    def _np_recipient_label(self):
        """The recipient as one text: the name, and for an organization its code before it. The NP name
        of the organization is not in it: a waybill compares this text before and after a change."""
        self.ensure_one()
        names = self._np_recipient_full_name()
        if self._np_is_org():
            return _("Organization %(code)s — %(name)s", code=self.np_recipient_edrpou or "—", name=names or "—")
        return names

    @api.constrains("np_recipient_phone")
    def _check_np_recipient_phone(self):
        for rec in self:
            phone = rec.np_recipient_phone
            if not np_utils.phone_is_empty(phone) and not np_utils.normalize_phone(phone):
                raise ValidationError(_("Phone must have the format +380XXXXXXXXX (10 digits after +38)."))

    def _np_check_recipient_phone(self):
        """Clear messages for the phone typed in the window: empty ('+38' alone is empty) or not a
        Ukrainian number."""
        self.ensure_one()
        phone = self.np_recipient_phone
        if np_utils.phone_is_empty(phone):
            raise UserError(_("Enter the recipient's phone in the format +380XXXXXXXXX (10 digits after +38)."))
        if not np_utils.normalize_phone(phone):
            raise UserError(_("Phone must have the format +380XXXXXXXXX (10 digits after +38)."))

    @api.model
    def _np_normalize_vals(self, vals):
        if "np_recipient_phone" in vals and vals["np_recipient_phone"]:
            phone = vals["np_recipient_phone"]
            # the bare prefix is an empty phone; a valid one is stored as +380XXXXXXXXX; a wrong one is refused
            if np_utils.phone_is_empty(phone):
                vals["np_recipient_phone"] = False
            elif np_utils.normalize_phone(phone):
                vals["np_recipient_phone"] = np_utils.normalize_phone(phone)
            else:
                raise ValidationError(_("Phone must have the format +380XXXXXXXXX (10 digits after +38)."))
        if vals.get("np_recipient_edrpou"):
            # stored as digits ('UA', spaces, hyphens dropped); a wrong code is refused by the constraint
            vals["np_recipient_edrpou"] = (np_utils.edrpou_digits(vals["np_recipient_edrpou"])
                                           or vals["np_recipient_edrpou"].strip())
        return vals

    @api.model_create_multi
    def create(self, vals_list):
        return super().create([self._np_normalize_vals(vals) for vals in vals_list])

    def write(self, vals):
        return super().write(self._np_normalize_vals(vals))

    def _np_missing_fields(self):
        """Labels of required Nova Poshta fields that are empty (depends on the delivery type)."""
        self.ensure_one()
        required = ["np_delivery_kind", "np_city_id", "np_recipient_last_name",
                    "np_recipient_first_name", "np_recipient_phone"]
        empty = {"np_recipient_phone": np_utils.phone_is_empty(self.np_recipient_phone)}
        if self._np_is_org():
            required.insert(2, "np_recipient_edrpou")
        if self.np_delivery_kind == "address":
            required += ["np_street_id", "np_house"]
        else:
            required.append("np_warehouse_id")
        if self.np_cargo_type == "TiresWheels" and "np_cargo_detail_ids" in self._fields:
            # NP needs CargoDetails for this type: at least one row, every row with a kind and a quantity
            rows = self.np_cargo_detail_ids
            required.append("np_cargo_detail_ids")
            empty["np_cargo_detail_ids"] = not rows or not all(row._np_is_complete() for row in rows)
        return [self._fields[name].get_description(self.env)["string"]
                for name in required if empty.get(name, not self[name])]

    def _np_weight_warning(self):
        """Text warning when the parcel is heavier than the branch accepts, else False.

        One place: its weight against the smaller of the two limits of the branch (as before). Several
        places: every place against the limit of one place, the sum against the total limit."""
        self.ensure_one()
        wh = self.np_warehouse_id
        if not wh or self.np_delivery_kind == "address":
            return False
        seats = self._np_seat_list()
        if len(seats) == 1:
            weight_kg = self._np_weight_in_kg(self.np_total_weight)
            limits = [lim for lim in (wh.max_weight_total, wh.max_weight_place) if lim]
            if limits and weight_kg > min(limits):
                return _("Total weight %(weight).2f kg is above the limit of the branch (%(limit).2f kg).",
                         weight=weight_kg, limit=min(limits))
            return False
        messages = []
        if wh.max_weight_place:
            for number, seat in enumerate(seats, 1):
                if seat["weight_kg"] > wh.max_weight_place:
                    messages.append(_(
                        "Place %(number)s: weight %(weight).2f kg is above the limit of one place of the "
                        "branch (%(limit).2f kg).",
                        number=number, weight=seat["weight_kg"], limit=wh.max_weight_place))
        total = sum(seat["weight_kg"] for seat in seats)
        if wh.max_weight_total and total > wh.max_weight_total:
            messages.append(_("Total weight %(weight).2f kg is above the limit of the branch (%(limit).2f kg).",
                              weight=total, limit=wh.max_weight_total))
        return "\n".join(messages) or False

    def _np_documents_weight_value(self):
        """Weight of documents as the selection value ('0.1', '0.5', '1'), False if NP would refuse it."""
        self.ensure_one()
        weight = self._np_weight_in_kg(self.np_total_weight)
        for value, _label in const.DOCUMENTS_WEIGHTS:
            if abs(weight - float(value)) < 0.001:
                return value
        return False

    def _np_cargo_warning(self):
        """Text warnings for the chosen cargo type (they never block anything), else False."""
        self.ensure_one()
        messages = []
        cargo = self.np_cargo_type
        if cargo == "Documents":
            weight_kg = self._np_weight_in_kg(self.np_total_weight)
            if weight_kg > 1 + 1e-9:
                # 19.0.1.55.0: heavier documents get no weight of their own (before: 1 kg)
                messages.append(_("The documents weigh %(weight)s kg, and Nova Poshta takes documents of 0.1, "
                                  "0.5 or 1 kg only. Choose 'Parcels and cargo'.",
                                  weight=np_utils.format_number(self.env, weight_kg, 2)))
            elif not self._np_documents_weight_value():
                messages.append(_("Documents are accepted with a weight of 0.1, 0.5 or 1 kg. "
                                  "Choose the weight."))
            if self.np_cod:
                messages.append(_(
                    "Cash on delivery for documents may be refused by Nova Poshta. "
                    "Check it or choose 'Parcel'."))
        if cargo == "Pallet" and not all(all(seat["dims_cm"]) for seat in self._np_seat_list()):
            messages.append(_("Pallets: enter the length, width and height of every place."))
        if cargo in const.CARGO_TYPES_UNCHECKED:
            messages.append(_(
                "The rules of this cargo type are not verified. "
                "Check the waybill in the Nova Poshta account."))
        if cargo == "TiresWheels":
            messages += self._np_tires_warnings()
        messages += self._np_postomat_warnings()
        return "\n".join(messages) or False

    def _np_is_postomat(self):
        """True when the parcel goes to a parcel locker.

        By the delivery kind; an order saved before the kinds were told apart may hold a
        parcel locker under the kind "branch", so the chosen branch decides too.
        """
        self.ensure_one()
        if self.np_delivery_kind == "address":
            return False
        return self.np_delivery_kind == "postomat" or self.np_warehouse_id.kind == "postomat"

    def _np_sender_payload(self):
        """Stored request of the waybill whose sender point counts (the window of a created waybill), or
        None: the current setting of the delivery method (a new waybill)."""
        return None

    def _np_sender_point(self):
        """The branch / parcel locker where the parcel is handed in: the point of the waybill (its stored
        request, see _np_sender_payload), else the point chosen for this shipment, else the point of the
        delivery method."""
        self.ensure_one()
        carrier = self.carrier_id
        if not carrier or carrier.delivery_type != "novaposhta":
            return self.env["np.warehouse"]
        payload = self._np_sender_payload()
        if payload is not None:
            return carrier._np_sender_point(payload)
        return self.np_sender_warehouse_id or carrier._np_sender_point()

    def _np_sender_city(self):
        """City of the sender (CitySender of the rate and of the waybill)."""
        self.ensure_one()
        return self._np_sender_point().city_id or self.carrier_id.np_sender_city_id

    def _np_from_postomat(self):
        """True when the sender hands the parcel in at a parcel locker
        (Nova Poshta API docs)."""
        self.ensure_one()
        carrier = self.carrier_id
        if not carrier or carrier.delivery_type != "novaposhta":
            return False
        payload = self._np_sender_payload()
        if payload is None and self.np_sender_warehouse_id:
            return self.np_sender_warehouse_id.kind == "postomat"
        return carrier._np_sender_postomat(payload)

    def _np_any_postomat(self):
        """True when a parcel locker is on either side: the rules of a parcel locker apply."""
        self.ensure_one()
        return self._np_is_postomat() or self._np_from_postomat()

    def _np_send_blockers(self):
        """Texts of the problems that make NP refuse the waybill; the waybill is not sent with them.

        Warnings of a parcel locker (of the recipient or of the sender) are blockers here (the rules are
        from the NP documentation), plus: a branch NP forbids to choose, and a parcel (not documents)
        without box dimensions; from a parcel locker documents need the dimensions too.
        """
        self.ensure_one()
        messages = []
        wh = self.np_warehouse_id
        if self.np_delivery_kind != "address" and wh.deny_to_select:
            messages.append(_(
                "Nova Poshta does not allow waybills to and from '%s'. Choose another branch.", wh.display_name))
        point = self.np_sender_warehouse_id
        if point and self._np_sender_payload() is None:
            if point.deny_to_select or point.only_receiving:
                messages.append(_(
                    "Nova Poshta does not accept parcels at '%s'. Choose another sender point.", point.display_name))
            elif bool(point.prod_environment) != bool(self.carrier_id.prod_environment):
                messages.append(_(
                    "The sender point '%s' belongs to the other connection mode (test / production). Choose "
                    "the sender point again.", point.display_name))
        if self._np_any_postomat():
            messages += self._np_postomat_warnings()
            from_locker = self._np_from_postomat()
            if self.np_cargo_type != "Documents" or from_locker:
                if not all(all(seat["dims_cm"]) for seat in self._np_seat_list()):
                    if self.np_cargo_type == "Documents":
                        messages.append(_(
                            "Sending from a parcel locker needs the dimensions of the place, for documents "
                            "too: enter the length, width and height."))
                    else:
                        messages.append(_(
                            "A parcel locker needs the dimensions of the parcel: choose a box "
                            "that has length, width and height."))
        return messages

    def _np_postomat_warnings(self):
        """Warnings for the rules of a parcel locker of the recipient and of the sender; they never
        block anything here (_np_send_blockers makes them blockers of a new waybill)."""
        self.ensure_one()
        to_locker = self._np_is_postomat()
        from_locker = self._np_from_postomat()
        if not (to_locker or from_locker):
            return []
        messages = []
        if self.np_cargo_type and self.np_cargo_type not in const.POSTOMAT_CARGO_TYPES:
            if to_locker:
                messages.append(_("A parcel locker accepts only the cargo types 'Parcel' and 'Documents'."))
            else:
                messages.append(_(
                    "From a parcel locker Nova Poshta sends only the cargo types 'Parcel' and 'Documents'."))
        order = self.order_id if "order_id" in self._fields else self
        declared = self.carrier_id._np_from_order_currency(order, self.np_declared_value or 0.0)
        limits = []
        if to_locker:
            wh = self.np_warehouse_id
            limit = const.POSTOMAT_MAX_COST
            if wh.max_declared_cost:
                limit = min(limit, wh.max_declared_cost)
            limits.append((limit, False))
        if from_locker:
            limits.append((const.FROM_POSTOMAT_MAX_COST, True))
        limit, of_sender = min(limits)
        if declared > limit:
            if of_sender:
                messages.append(_(
                    "The declared value %(value)d UAH is above the limit of sending from a parcel locker "
                    "(%(limit)d UAH).", value=declared, limit=limit))
            else:
                messages.append(_(
                    "The declared value %(value)d UAH is above the limit of the parcel locker (%(limit)d UAH).",
                    value=declared, limit=limit))
        seats = self._np_seat_list()
        if len(seats) > 1:
            messages.append(self._np_postomat_seats_text(len(seats), sender=from_locker and not to_locker))
        weight = (self._np_weight_in_kg(self.np_total_weight) if len(seats) == 1
                  else max(seat["weight_kg"] for seat in seats))
        if weight > const.POSTOMAT_MAX_WEIGHT:
            messages.append(_("The weight %(weight).2f kg is above the limit of a parcel locker (%(limit).0f kg).",
                              weight=weight, limit=const.POSTOMAT_MAX_WEIGHT))
        if self.np_cargo_type != "Documents" or from_locker:
            limit = sorted(const.POSTOMAT_MAX_DIMS_CM, reverse=True)
            for seat in seats:
                dims = sorted(seat["dims_cm"], reverse=True)
                if dims[0] and any(d > m for d, m in zip(dims, limit)):
                    messages.append(_(
                        "The box is bigger than a parcel locker accepts (up to %(length).0f x %(width).0f x %(height).0f cm).",
                        length=const.POSTOMAT_MAX_DIMS_CM[0], width=const.POSTOMAT_MAX_DIMS_CM[1],
                        height=const.POSTOMAT_MAX_DIMS_CM[2]))
                    break
        return messages

    def _np_from_postomat_note(self, point=None):
        """Note of sending from a parcel locker (never blocks anything), else False. `point`: the point
        to describe (the tab of the order shows the point of its waybill); by default the current one."""
        self.ensure_one()
        if point is None:
            if not self._np_from_postomat():
                return False
            point = self._np_sender_point()
        elif point.kind != "postomat":
            return False
        return _("Sent from the parcel locker %(point)s: one place, up to 20 kg and 60 x 40 x 30 cm, declared "
                 "value up to 10000 UAH. The price is calculated as from a branch (Nova Poshta has no price "
                 "request for a parcel locker of the sender); the real price comes with the waybill. Nova Poshta "
                 "deletes the waybill if the sender does not hand the parcel in at the parcel locker within 6 hours.",
                 point=point.display_name or "?")

    @api.model
    def _np_postomat_seats_text(self, count, sender=False):
        """Nova Poshta takes one place per waybill to and from a parcel locker (Nova Poshta API docs):
        a hard rule."""
        if sender:
            return _("Sending from a parcel locker takes one place, and there are places: %(count)s. Nova Poshta "
                     "accepts only one place per waybill from a parcel locker. Remove the extra places or send "
                     "from a branch (delivery method).", count=count)
        return _("A parcel locker takes one place, and there are places: %(count)s. Nova Poshta accepts only "
                 "one place per waybill to a parcel locker. Remove the extra places or change the delivery "
                 "type to 'Branch'.", count=count)

    def _np_multi_seat_rows(self):
        """Place records that describe the parcel (two places or more; one row of the window only mirrors
        its fields, see choose.delivery.carrier), or an empty recordset: then the one place is in the fields of the record. Places are only for
        'Parcels and cargo' and 'Pallets' (const.CARGO_TYPES_SEATS); other types always send one place from the fields."""
        self.ensure_one()
        if "np_seat_ids" not in self._fields:
            return None
        rows = self.np_seat_ids
        if (self.np_cargo_type or "Parcel") not in const.CARGO_TYPES_SEATS:
            return rows.browse()
        return rows

    def _np_cargo_code(self):
        """CargoType for Nova Poshta: the type of the record (False when empty: the delivery method decides)."""
        self.ensure_one()
        return self.np_cargo_type or False

    def _np_description_contents(self):
        """[{product: qty}] of the places for the description of the waybill, or None (all the goods):
        one place, other cargo types, or a place without known goods (added by hand)."""
        self.ensure_one()
        rows = self._np_multi_seat_rows()
        if not rows:
            return None
        contents = [row._np_contents() for row in rows]
        return None if any(not seat for seat in contents) else contents

    def _np_row_seat(self, row):
        """A place record as plain values for the request (weight in kg, size in cm, volume in m³)."""
        dims = row._np_dims_cm()
        if not all(dims) and row.np_package_type_id:
            dims = [np_utils.odoo_length_to_cm(self.env, row.np_package_type_id[f])
                    for f in ("packaging_length", "width", "height")]
        package = row.np_package_type_id
        return {
            "weight_kg": self._np_weight_in_kg(row.np_weight),
            "dims_cm": list(dims),
            "volume_m3": round(dims[0] * dims[1] * dims[2] / 1_000_000, 6) if all(dims) else 0.0,
            "pack_ref": package.np_pack_ref if row.np_packaging_kind == "np" and package else False,
        }

    def _np_seat_list(self):
        """Places as they go to Nova Poshta: [{"weight_kg", "dims_cm", "volume_m3", "pack_ref"}]."""
        self.ensure_one()
        vals = self._np_rate_values()
        if vals["seats"]:
            return vals["seats"]
        return [{key: vals[key] for key in ("dims_cm", "volume_m3", "pack_ref")}
                | {"weight_kg": vals["weight_kg"]}]

    def _np_rate_values(self):
        """Plain values for the rate request (same on the order and on the wizard)."""
        self.ensure_one()
        documents = self.np_cargo_type == "Documents"
        tires = self.np_cargo_type == "TiresWheels"
        # Documents have no box: only the weight goes to the seat. From a parcel locker NP needs the
        # dimensions of the place for documents too (Nova Poshta API docs): the typed ones, no box.
        # Tires and wheels: no box and no dimensions, the weight of the directory only (CargoDetails).
        package = self.np_package_type_id if not (documents or tires) else self.env["stock.package.type"]
        if tires:
            dims = [0.0] * 3
        elif not documents:
            dims = self._np_dims_cm()
        elif self._np_from_postomat():
            dims = [self.np_length_cm or 0.0, self.np_width_cm or 0.0, self.np_height_cm or 0.0]
        else:
            dims = [0.0] * 3
        # The volume of the place is length x width x height; without dimensions the stored one.
        volume = round(dims[0] * dims[1] * dims[2] / 1_000_000, 6) if all(dims) else (self.np_volume or 0.0)
        rows = self._np_multi_seat_rows()
        # Several places (Parcel only): every place on its own; the weight of the waybill is their sum.
        seats = [self._np_row_seat(row) for row in rows] if rows else None
        return {
            "kind": self.np_delivery_kind,
            "city_ref": self.np_city_id.ref,
            "sender_city_ref": self._np_sender_city().ref,
            "seats": seats,
            "weight_kg": (sum(seat["weight_kg"] for seat in seats) if seats
                          else self._np_weight_in_kg(self.np_total_weight)),
            "volume_m3": (volume if all(dims) else 0.0) if (documents or tires) else volume,
            "dims_cm": dims,
            "dims_m": [d / 100.0 for d in dims],
            "pack_ref": package.np_pack_ref if self.np_packaging_kind == "np" and package else False,
            "cod": bool(self.np_cod),
            "cod_amount": self.np_cod_amount or 0.0,
            "payer": self.np_payer_type,
            "backward_payer": self.np_backward_payer_type,
            "cargo_type": self._np_cargo_code(),
            "cargo_details": self._np_cargo_details(),
            "declared": self.np_declared_value or 0.0,
        }

    def _np_box_dims_cm(self):
        """Dimensions of the chosen box in centimeters (zeros without a box)."""
        self.ensure_one()
        package = self.np_package_type_id
        if not package:
            return [0.0] * 3
        return [np_utils.odoo_length_to_cm(self.env, package[f])
                for f in ("packaging_length", "width", "height")]

    def _np_dims_cm(self):
        """Length, width, height of the place in centimeters.

        'Nova Poshta packaging': always the box. 'Own box': the typed values; when all three are
        empty, those of the chosen box (orders saved before the fields existed).
        """
        self.ensure_one()
        own = [self.np_length_cm, self.np_width_cm, self.np_height_cm]
        if self.np_packaging_kind != "np" and any(own):
            return own
        return self._np_box_dims_cm()

    def _np_tires_rows(self):
        """Rows of the table 'Tires and wheels' (np_cargo_detail_ids of the order or of the window)."""
        self.ensure_one()
        if "np_cargo_detail_ids" not in self._fields:
            return []
        return list(self.np_cargo_detail_ids)

    def _np_tires_amounts(self):
        """{kind: quantity} of the complete rows, in the order of the rows; a kind given in several rows is
        one kind with the quantities added up (decision of the owner: NP gets each kind once)."""
        self.ensure_one()
        amounts = {}
        for row in self._np_tires_rows():
            if row._np_is_complete():
                amounts[row.np_tires_wheels_id] = amounts.get(row.np_tires_wheels_id, 0) + row.np_amount
        return amounts

    def _np_cargo_details(self):
        """CargoDetails of NP (only for 'Tires and wheels'): one item per kind, else []."""
        self.ensure_one()
        if self.np_cargo_type != "TiresWheels":
            return []
        return [{"CargoDescription": kind.ref, "Amount": "%d" % amount}
                for kind, amount in self._np_tires_amounts().items()]

    def _np_tires_weight_kg(self):
        """Weight of the complete rows by the directory (weight of one item x quantity), kg; None when there
        is no complete row or a kind has no weight (then the weight of the goods of the order is used)."""
        self.ensure_one()
        amounts = self._np_tires_amounts()
        if not amounts or any(kind.weight <= 0 for kind in amounts):
            return None
        return round(sum(kind.weight * amount for kind, amount in amounts.items()), 3)

    def _np_tires_warnings(self):
        """Yellow texts of the table 'Tires and wheels' (they never block: _np_missing_fields does)."""
        self.ensure_one()
        rows = self._np_tires_rows()
        if not rows:
            return [_("Tires and wheels: add a kind and the quantity.")]
        messages = []
        for number, row in enumerate(rows, 1):
            if not row.np_tires_wheels_id:
                messages.append(_("Row %s: choose the kind.", number))
            elif row.np_amount <= 0:
                messages.append(_("Row %s: enter the quantity.", number))
        kinds = [row.np_tires_wheels_id for row in rows if row.np_tires_wheels_id]
        for kind in dict.fromkeys(kind for kind in kinds if kinds.count(kind) > 1):
            messages.append(_("The kind «%s» is given several times: its quantities are added up in the "
                              "waybill.", kind.display_name))
        unknown = [kind.display_name for kind in self._np_tires_amounts() if kind.weight <= 0]
        if unknown:
            messages.append(_("The weight of the kind is unknown in the directory (%s): the weight of the goods "
                              "of the order is used.", ", ".join(unknown)))
        return messages

    @api.model
    def _np_cargo_detail_create_vals(self, details):
        """Commands of the rows 'Tires and wheels' for plain values [{"kind", "amount"}] (all replaced)."""
        return [Command.clear()] + [Command.create({
            "sequence": number, "np_tires_wheels_id": detail["kind"].id, "np_amount": detail["amount"],
        }) for number, detail in enumerate(details, 1)]

    def _np_weight_from_kg(self, weight_kg):
        """kg -> database weight unit (kg or lb)."""
        uom_name = self.env["product.template"]._get_weight_uom_name_from_ir_config_parameter()
        if uom_name in ("lb", "lbs"):
            return round(weight_kg / 0.45359237, 3)
        return weight_kg

    def _np_weight_in_kg(self, weight):
        """Database weight unit (kg or lb) -> kg."""
        uom_name = self.env["product.template"]._get_weight_uom_name_from_ir_config_parameter()
        if uom_name in ("lb", "lbs"):
            return (weight or 0.0) * 0.45359237
        return weight or 0.0


class SaleOrder(models.Model):
    _name = "sale.order"
    _inherit = ["sale.order", "np.shipment.mixin"]

    np_carrier_delivery_type = fields.Selection(related="carrier_id.delivery_type")
    # Places of the waybill: only when there are two or more (cargo 'Parcel'). One place is kept in the
    # Nova Poshta fields of the order (box, size, weights) and has no record here; with several places
    # those fields hold place 1 (box, size) and the totals (weights, volume).
    np_seat_ids = fields.One2many("sale.order.np.seat", "order_id", string="NP places", copy=True)
    # 'Tires and wheels': the kinds and quantities of CargoDetails (several kinds in one waybill, 19.0.1.50.0)
    np_cargo_detail_ids = fields.One2many("sale.order.np.cargo.detail", "order_id", string="Tires and wheels",
                                          copy=True)
    np_seat_count = fields.Integer(string="NP places count", compute="_compute_np_seat_count")
    # The goods of the order when the shipping window saved it (sale.order._np_cargo_goods_key): the window
    # says when the goods changed after that and the type by the goods differs (19.0.1.55.0). Empty: an
    # order saved before, no such hint.
    np_cargo_goods_key = fields.Char(string="Goods at the last save", copy=False, readonly=True)
    # The organization as Nova Poshta knows it (Counterparty.save Organization), written when the waybill is
    # created or its recipient changed; cleared when the type or the code of the order changes.
    np_recipient_org_name = fields.Char(string="Company name", copy=False, readonly=True)
    np_recipient_ownership = fields.Char(string="Ownership form", copy=False, readonly=True)
    # Cash on delivery fee of the last NP calculation (part of the delivery price, order currency).
    np_cod_fee = fields.Monetary(string="NP cash on delivery fee", currency_field="currency_id",
                                 copy=False, readonly=True)
    # COD amount the window filled in by itself (the goods total). Equal to np_cod_amount: the amount
    # was not typed by hand, so the waybill takes the goods total of that moment. 0 (orders before
    # 19.0.1.43.1, typed amounts): the amount is kept as it is.
    np_cod_amount_auto = fields.Float(string="Automatic COD amount", digits="Product Price",
                                      copy=False, readonly=True)
    np_cod_hint = fields.Char(string="Cash on delivery differs from the goods", compute="_compute_np_cod_hint")
    # Last transfer of the order that has a waybill (several with backorders).
    np_picking_id = fields.Many2one("stock.picking", compute="_compute_np_picking", store=True, string="NP transfer")
    np_ttn_number = fields.Char(related="np_picking_id.np_ttn_number", string="NP waybill number")
    np_state = fields.Selection(related="np_picking_id.np_state", string="NP status")
    # the waybill that carries the cash on delivery (partial shipment: the first live one), else the last one
    np_cod_state = fields.Selection(const.NP_COD_STATES, string="NP cash on delivery", compute="_compute_np_cod_state")
    np_estimated_date = fields.Date(related="np_picking_id.np_estimated_date", string="Expected delivery date")
    np_delivery_expected = fields.Char(string="Expected delivery", compute="_compute_np_delivery_expected")
    # What this module wrote to commitment_date: while both are equal the date is ours, otherwise the
    # manager's and it is not touched.
    np_commitment_date = fields.Datetime(string="Delivery Date written from NP", copy=False, readonly=True)
    np_tracking_url = fields.Char(related="np_picking_id.carrier_tracking_url", string="NP tracking")
    # 'Change waybill' (19.0.1.52.0): shown instead of 'Update shipping cost' when the order has a waybill
    # and it can be changed (exactly one, editable); else the gray reason (mode 'View only').
    np_has_waybill = fields.Boolean(string="The order has a waybill", compute="_compute_np_waybill_edit")
    np_can_edit_waybill = fields.Boolean(string="Waybill can be edited", compute="_compute_np_waybill_edit")
    np_edit_waybill_hint = fields.Char(string="Why the waybill cannot be edited", compute="_compute_np_waybill_edit")
    np_waybill_diff = fields.Text(string="Order differs from the waybill", compute="_compute_np_waybill_edit")
    # Tab 'Nova Poshta' (read only): cost, sender point, weight in one line
    # NP delivery price of the last calculation of the window (order currency; empty before 19.0.1.48.0)
    np_cost_delivery = fields.Monetary(string="NP delivery cost", currency_field="currency_id",
                                       copy=False, readonly=True)
    np_delivery_amount = fields.Monetary(string="Delivery line amount", currency_field="currency_id",
                                         compute="_compute_np_delivery_amount")
    np_sender_point_id = fields.Many2one("np.warehouse", string="Sender point in use",
                                         compute="_compute_np_sender_view")
    np_sender_point_kind = fields.Selection(const.WAREHOUSE_KINDS, string="Send type",
                                            compute="_compute_np_sender_view")
    np_sender_point_city_id = fields.Many2one("np.city", string="Sender city", compute="_compute_np_sender_view")
    np_sender_note = fields.Text(string="Sender point note", compute="_compute_np_sender_view")
    np_weight_note = fields.Char(string="Weight parts", compute="_compute_np_weight_note")
    np_weight_uom_name = fields.Char(string="Weight unit", compute="_compute_np_weight_note")

    @api.depends("order_line.is_delivery", "order_line.price_subtotal")
    def _compute_np_delivery_amount(self):
        for order in self:
            order.np_delivery_amount = sum(order.order_line.filtered("is_delivery").mapped("price_subtotal"))

    @api.depends("carrier_id", "np_sender_warehouse_id", "picking_ids.np_ttn_number", "picking_ids.np_doc_payload",
                 "np_sender_warehouse_id.kind", "np_sender_warehouse_id.city_id")
    def _compute_np_sender_view(self):
        """The point that counts now: of the only waybill of the order (its stored request), else the one
        chosen in the window, else the point of the delivery method."""
        for order in self:
            point = order.env["np.warehouse"]
            if order.carrier_id.delivery_type == "novaposhta":
                pickings = order._np_waybill_pickings()
                payload = pickings._np_payload_dict() if len(pickings) == 1 else {}
                point = order.carrier_id._np_sender_point(payload) if payload else order._np_sender_point()
            order.np_sender_point_id = point
            order.np_sender_point_kind = point.kind
            order.np_sender_point_city_id = point.city_id
            order.np_sender_note = order._np_from_postomat_note(point) if point else False

    @api.depends("np_goods_weight", "np_box_weight")
    def _compute_np_weight_note(self):
        uom = self.env["product.template"]._get_weight_uom_name_from_ir_config_parameter()
        for order in self:
            order.np_weight_uom_name = uom
            order.np_weight_note = _(
                "goods %(goods)s + box %(box)s",
                goods=formatLang(self.env, order.np_goods_weight, digits=2),
                box=formatLang(self.env, order.np_box_weight, digits=2),
            ) if order.np_box_weight and order.np_goods_weight else False

    @api.depends("carrier_id", "np_cod", "np_cod_amount", "np_cod_amount_auto", "order_line.price_total",
                 "np_picking_id.np_doc_payload")
    def _compute_np_cod_hint(self):
        """The cash on delivery is the goods only: say when the order or its waybill differs."""
        for order in self:
            order.np_cod_hint = False
            carrier = order.carrier_id
            if carrier.delivery_type != "novaposhta":
                continue
            currency = order.currency_id
            goods = currency.round(order._np_goods_total())
            goods_text = formatLang(self.env, goods, currency_obj=currency)
            payload = order.np_picking_id._np_payload_dict() if order.np_picking_id.np_ttn_number else {}
            if payload:
                cod = np_utils.cod_amount(payload)
                if cod and cod != "?" and int(float(cod)) != carrier._np_cod_amount_uah(order, goods):
                    order.np_cod_hint = _(
                        "The cash on delivery of waybill %(number)s (%(amount)s UAH) is not the goods total "
                        "(%(goods)s). The waybill does not change by itself: change the amount in 'Update "
                        "shipping cost' if it should.",
                        number=order.np_picking_id.np_ttn_number, amount=cod, goods=goods_text)
                continue
            if not order.np_cod or currency.is_zero(goods - order.np_cod_amount):
                continue
            values = {"amount": formatLang(self.env, order.np_cod_amount, currency_obj=currency),
                      "goods": goods_text}
            if order._np_cod_amount_is_manual():
                order.np_cod_hint = _(
                    "The cash on delivery amount (%(amount)s) was typed by hand and is not the goods total "
                    "(%(goods)s).", **values)
            else:
                order.np_cod_hint = _(
                    "The cash on delivery amount (%(amount)s) is not the goods total (%(goods)s): the waybill "
                    "will take the goods total when it is created.", **values)

    def _np_set_org_info(self, organization):
        """The name and the ownership form Nova Poshta gave for the organization of the order (after a
        waybill or a change of its recipient); also shown in the saved contacts of that code."""
        self.ensure_one()
        organization = organization or {}
        # sudo: the waybill is made by the person who validates the transfer (not always a salesman)
        self.sudo().write({"np_recipient_org_name": organization.get("name") or False,
                           "np_recipient_ownership": organization.get("ownership") or False})
        partner = self.partner_shipping_id
        if partner and organization.get("name"):
            partner.sudo()._np_remember_org_name(self.np_recipient_edrpou, organization["name"])

    @api.depends("np_seat_ids")
    def _compute_np_seat_count(self):
        for order in self:
            order.np_seat_count = len(order.np_seat_ids)

    @api.depends("picking_ids.np_ttn_number")
    def _compute_np_picking(self):
        for order in self:
            pickings = order.picking_ids.filtered("np_ttn_number").sorted("id")
            order.np_picking_id = pickings[-1:] if pickings else False

    @api.depends("np_picking_id.np_cod_state", "picking_ids.np_cod_state", "picking_ids.np_ttn_number",
                 "picking_ids.np_state", "picking_ids.np_doc_payload")
    def _compute_np_cod_state(self):
        for order in self:
            order.np_cod_state = (order._np_cod_picking() or order.np_picking_id).np_cod_state

    @api.depends("picking_ids.np_ttn_number", "picking_ids.np_state", "picking_ids.np_estimated_date",
                 "picking_ids.np_scheduled_delivery")
    def _compute_np_delivery_expected(self):
        for order in self:
            pickings = order._np_delivery_pickings()
            latest = order._np_latest_delivery(pickings)
            text = np_utils.format_np_delivery(latest.np_scheduled_delivery, latest.np_estimated_date) \
                if latest else False
            if text and len(pickings) > 1:
                text = order.env._("%(date)s (waybill %(number)s)", date=text, number=latest.np_ttn_number)
            order.np_delivery_expected = text

    def _np_delivery_pickings(self):
        """Transfers whose waybill carries goods to the customer (returns are not)."""
        self.ensure_one()
        return self._np_waybill_pickings().filtered(lambda p: p.picking_type_code != "incoming")

    def _np_latest_delivery(self, pickings):
        """The waybill that arrives last: then the customer has everything. On the same day a waybill
        whose time is not known yet counts as the later one."""
        dated = pickings.filtered("np_estimated_date")
        if not dated:
            return dated
        return max(dated, key=lambda p: (p.np_estimated_date, p.np_scheduled_delivery or datetime.max, p.id))

    def _np_sync_commitment_date(self, dropped=None):
        """Write the planned delivery of NP to commitment_date (option of the delivery method).

        Written only when the NP time differs from what we wrote last and the date of the order is
        empty or still ours. Parcels that did not reach the customer do not count; once every other
        one is received the date stays. `dropped` is not None when a waybill was cancelled: its time
        (False if unknown); then our date is replaced by the one of the other waybills or cleared.
        """
        self.ensure_one()
        if self.state == "cancel":
            return
        pickings = self._np_delivery_pickings().filtered(lambda p: p.np_state not in const.NP_COD_LOST_STATES)
        latest = self._np_latest_delivery(pickings)
        enabled = latest.carrier_id.np_write_commitment_date if latest else False
        target = latest.np_scheduled_delivery if enabled else False
        marker, current = self.np_commitment_date, self.commitment_date
        ours = bool(marker) and current == marker
        if current and not ours:
            return   # typed by the manager
        if dropped is None:
            # only a new NP time is written: a date the manager erased stays erased until NP changes it
            if not target or target == marker or not pickings.filtered(lambda p: p.np_state != "received"):
                return
        else:
            if latest and not enabled and dropped != marker:
                return   # option off: only a date taken from the cancelled waybill is removed
            if (current and target == marker) or (not current and (not target or target == marker)):
                return
        # np_keep_move_deadline: see stock.move.write
        self.with_company(self.company_id).with_context(np_keep_move_deadline=True).write(
            {"commitment_date": target, "np_commitment_date": target})

    @api.depends("picking_ids.np_ttn_number", "picking_ids.np_state", "picking_ids.np_doc_payload",
                 "picking_ids.np_cod_state", "picking_ids.np_edit_blocked", "carrier_id.np_allow_edit",
                 *NP_ORDER_FIELDS,
                 "np_seat_ids")
    def _compute_np_waybill_edit(self):
        for order in self:
            pickings = order._np_waybill_pickings()
            order.np_has_waybill = bool(pickings)
            order.np_can_edit_waybill = False
            order.np_edit_waybill_hint = False
            order.np_waybill_diff = False
            if len(pickings) > 1:
                order.np_edit_waybill_hint = order._np_several_waybills_text()
                continue
            if not pickings:
                continue
            silent, hints = pickings._np_edit_problems()
            order.np_can_edit_waybill = not silent and not hints
            if hints:
                order.np_edit_waybill_hint = hints[0]
            diff = pickings._np_order_diff_text()
            if diff:
                order.np_waybill_diff = _("The order data differs from the waybill: %s.", diff)

    def _np_several_waybills_text(self):
        return _("The order has several waybills. Changing is available only for an order with one waybill.")

    def action_open_delivery_wizard(self):
        """The window of the core. With a waybill: the title 'Change waybill', and the status of the only
        waybill is asked again when it is older than const.STATUS_FRESH_MINUTES (a label printed in the
        Nova Poshta account turns the window into 'View only'). A network error does not stop the window."""
        res = super().action_open_delivery_wizard()
        if len(self) != 1 or not self.env.context.get("carrier_recompute"):
            return res
        pickings = self._np_waybill_pickings()
        if not pickings:
            return res
        res["name"] = _("Change waybill")
        if len(pickings) == 1 and pickings.np_can_edit:
            pickings._np_refresh_if_stale()
        return res

    def _np_waybill_pickings(self):
        """Transfers of the order that have a Nova Poshta waybill now (a cancelled one has no number)."""
        self.ensure_one()
        return self.picking_ids.filtered(lambda p: p.np_ttn_number and p.np_state != "cancelled")

    def _np_backward_picking(self, cargo_type, exclude=None):
        """The live waybill transfer of the order (other than `exclude`) whose waybill carries the
        BackwardDeliveryData element `cargo_type` (Money: cash on delivery, Documents: return of documents),
        else empty. Partial shipment: only the first live waybill of the order has the service; when it is
        cancelled (or deleted by NP) the next new waybill gets it again."""
        self.ensure_one()
        return self._np_waybill_pickings().filtered(
            lambda p: p != exclude and np_utils.backward_item(p._np_payload_dict(), cargo_type))[:1]

    def _np_return_docs_picking(self, exclude=None):
        """The live waybill transfer that carries the return of documents (see _np_backward_picking)."""
        return self._np_backward_picking("Documents", exclude)

    def _np_cod_picking(self, exclude=None):
        """The live waybill transfer that carries the cash on delivery (see _np_backward_picking)."""
        return self._np_backward_picking("Money", exclude)

    def _np_cod_note(self):
        """Yellow hint of a partial shipment: the cash on delivery went with the first waybill and a transfer
        of the order still has no waybill (its waybill is made without it). Else False."""
        self.ensure_one()
        sent = self._np_cod_picking()
        if not (sent and self._np_waiting_pickings()):
            return False
        return _("Cash on delivery (the whole amount) went with the first waybill of the order (%s): the "
                 "waybills of the other transfers are made without it.", sent.np_ttn_number)

    def _np_waiting_pickings(self):
        """Outgoing transfers of the order that are not done and have no waybill yet."""
        self.ensure_one()
        return self.picking_ids.filtered(
            lambda p: not p.np_ttn_number and p.state not in ("done", "cancel")
            and p.picking_type_code == "outgoing")

    def _np_return_docs_note(self):
        """Blue hint of a partial shipment: the return of documents went with the first waybill and a
        transfer of the order still has no waybill (its waybill is made without it). Else False."""
        self.ensure_one()
        sent = self._np_return_docs_picking()
        if not (sent and self._np_waiting_pickings()):
            return False
        return _("Return delivery of documents goes only with the first waybill of the order (%s): the "
                 "waybills of the other transfers are made without it.", sent.np_ttn_number)

    def _np_goods_weight(self, carrier):
        """Weight of goods; products without weight count with the carrier's minimum weight."""
        self.ensure_one()
        weight = 0.0
        lines = self.order_line.filtered(
            lambda l: l.product_id.type == "consu" and not l.is_delivery
            and not l.display_type and l.product_uom_qty > 0)
        for line in lines:
            weight += line.product_qty * (line.product_id.weight or carrier.np_min_weight)
        return round(weight, 3)

    # ---- cargo type by the goods of the order (19.0.1.55.0; no window needed, also for the website) ----

    def _np_cargo_line_type(self, line, carrier):
        """(code, source) of one line: the product, its category up the parents, else the delivery method
        (source "carrier")."""
        code, source = line.product_id.product_tmpl_id._np_cargo_type_source()
        return (code, source) if code else (carrier.np_cargo_type or "Parcel", "carrier")

    def _np_cargo_by_goods(self, carrier):
        """The cargo type of the waybill by the goods of the order (mockup 44), or None without goods.

        Only goods count (_np_pack_lines: no services, no delivery). 'Documents' with another type go with it
        (their weight is in the weight of the goods; tires and wheels take the weight of the directory). One
        type left: that type; only documents: 'Documents'; several types: the type of the delivery method
        ("mixed"). Nothing is written.

        Returns {"cargo", "mixed", "types" (codes in the order of the lines), "documents_absorbed",
        "source" (the category of all the lines of the type, "goods", or "carrier" when no line has a type of
        its own), "tires" [{"kind", "amount"}] (one row per kind of the mode of the delivery method, then one
        row without a kind per line of unknown kind; the amount is the quantity of the line),
        "tires_missing" [product names without a kind], "tires_not_found" [names of kinds missing in the
        directory of the mode of the delivery method]}."""
        self.ensure_one()
        lines = self._np_pack_lines()
        if not lines:
            return None
        typed = [(line, *self._np_cargo_line_type(line, carrier)) for line in lines]
        types = list(dict.fromkeys(code for _line, code, _source in typed))
        others = [code for code in types if code != "Documents"]
        mixed = len(others) > 1
        if mixed:
            cargo = carrier.np_cargo_type or "Parcel"
        else:
            cargo = others[0] if others else "Documents"
        # a source is a text ("product", "carrier") or a category record: never compared with each other
        own = [source for _line, code, source in typed if code == cargo]
        if mixed:
            source = "goods"
        elif all(isinstance(src, str) and src == "carrier" for src in own):
            source = "carrier"
        elif all(not isinstance(src, str) for src in own) and len({src.id for src in own}) == 1:
            source = own[0]
        else:
            source = "goods"
        found = {"cargo": cargo, "mixed": mixed, "types": types, "source": source,
                 "documents_absorbed": "Documents" in types and cargo != "Documents" and not mixed,
                 "tires": [], "tires_missing": [], "tires_not_found": []}
        if cargo == "TiresWheels" and not mixed:
            found.update(self._np_tires_by_goods(carrier, [line for line, code, _s in typed if code == cargo]))
        return found

    def _np_tires_by_goods(self, carrier, lines):
        """Rows of the table 'Tires and wheels' from the lines (see _np_cargo_by_goods)."""
        amounts, empty, missing, not_found = {}, [], [], []
        for line in lines:
            template = line.product_id.product_tmpl_id
            amount = max(int(round(line.product_qty)), 1)
            kind = template._np_tires_kind_source()[0]
            mode_kind = kind._np_for_mode(carrier) if kind else kind
            if mode_kind:
                amounts[mode_kind] = amounts.get(mode_kind, 0) + amount
                continue
            empty.append({"kind": self.env["np.tires.wheels"], "amount": amount})
            if kind:
                not_found.append(kind.display_name)
            else:
                missing.append(line.product_id.display_name)
        rows = [{"kind": kind, "amount": amount} for kind, amount in amounts.items()] + empty
        return {"tires": rows, "tires_missing": missing, "tires_not_found": not_found}

    def _np_cargo_goods_key(self):
        """The goods of the order as a text (product and quantity of each line of goods), to see later whether
        they changed."""
        self.ensure_one()
        return ";".join(sorted("%d:%s" % (line.product_id.id, round(line.product_qty, 3))
                               for line in self._np_pack_lines()))

    # ---- automatic packing (one place; also for the website later) ----

    def _np_pack_lines(self):
        """Lines of goods to pack (as the goods weight and the fit hint): goods, not delivery, not
        notes, quantity in the unit of the product. The line of a combo is not goods: its item lines are."""
        self.ensure_one()
        return self.order_line.filtered(
            lambda l: l.product_id.type == "consu" and not l.is_delivery
            and not l.display_type and l.product_qty > 0)

    def _np_pack_boxes(self, carrier):
        """Boxes the packing may choose: own boxes and loaded Nova Poshta boxes of the data mode of
        the carrier, of no company or of the company of the order."""
        self.ensure_one()
        boxes = self.env["stock.package.type"].search([
            ("company_id", "in", (False, self.company_id.id)),
            "|", ("package_carrier_type", "in", ("none", False)),
            "&", ("package_carrier_type", "=", "novaposhta"), ("np_pack_ref", "!=", False)])
        return boxes.filtered(lambda b: np_utils.package_group(b, carrier.prod_environment))

    def _np_pack_order(self, carrier, postomat=False, group=None, warehouse=None):
        """Split the goods of the order into places and suggest a box for each (no network, nothing is
        written). Ready for the website module: no window is needed.

        Returns {"status": const.PACK_*, "reason", "seats": [places], "needed_seats", "problem_products",
        "goods_volume_cm3", "needed_volume_cm3", "largest", "product_box", "product_box_too_small",
        "goods_qty", "goods_kinds" (products of the goods), "seat_limit_kg"}; a place: {"package", "group", "from_product_box", "dims_cm",
        "box_volume_cm3", "goods_volume_cm3", "fill", "goods_weight", "box_weight", "weight",
        "contents": {product: qty}, "separate_product"}.
        Weights are in the weight unit of the database. postomat: only boxes a parcel locker accepts and
        one place only; group: only 'own' or only 'np' boxes (None: both, by the priority of the carrier);
        warehouse: the branch, its limit of one place (PlaceMaxWeightAllowed) limits every place.
        """
        self.ensure_one()
        Package, Product = self.env["stock.package.type"], self.env["product.product"]
        lines = self._np_pack_lines()
        qty_by_product = {}
        for line in lines:
            qty_by_product[line.product_id] = qty_by_product.get(line.product_id, 0.0) + line.product_qty
        packages = self._np_pack_boxes(carrier)
        if group:
            packages = packages.filtered(lambda p: np_utils.package_group(p, carrier.prod_environment) == group)
        items = []
        for product, qty in qty_by_product.items():
            tmpl = product.product_tmpl_id
            box = tmpl.np_default_package_id
            items.append({"key": product.id, "dims": tmpl._np_item_dims_cm(), "qty": qty,
                          "separate": tmpl.np_pack_separately,
                          "unit_weight": product.weight or carrier.np_min_weight,
                          "box_key": box.id if box and box in packages else None})
        boxes = [{"key": p.id, "group": np_utils.package_group(p, carrier.prod_environment),
                  "dims": tuple(np_utils.odoo_length_to_cm(self.env, p[f])
                                for f in ("packaging_length", "width", "height")),
                  "base_weight": p.base_weight, "max_weight": p.max_weight, "auto": p.np_autopack}
                 for p in packages]
        limits_kg = [lim for lim in ((warehouse.max_weight_place if warehouse else 0.0),
                                     (const.POSTOMAT_MAX_WEIGHT if postomat else 0.0)) if lim]
        seat_limit_kg = min(limits_kg) if limits_kg else 0.0
        res = np_utils.pack_seats(
            items, boxes, carrier.np_box_priority or "own_first", postomat=postomat,
            seat_weight_limit=self._np_weight_from_kg(seat_limit_kg) if seat_limit_kg else 0.0)

        def box_info(box):
            if not box:
                return None
            return {"package": Package.browse(box["key"]), "dims_cm": box["dims"],
                    "volume_cm3": box["dims"][0] * box["dims"][1] * box["dims"][2]}

        seats = [{
            "package": Package.browse(seat["box"]["key"]), "group": seat["group"],
            "from_product_box": seat["from_product_box"], "dims_cm": seat["dims"],
            "box_volume_cm3": seat["box_volume"], "goods_volume_cm3": seat["goods_volume"], "fill": seat["fill"],
            "goods_weight": seat["goods_weight"], "box_weight": seat["box_weight"], "weight": seat["weight"],
            "contents": {Product.browse(key): qty for key, qty in seat["contents"]},
            "separate_product": Product.browse(seat["separate_key"]) if seat["separate_key"] else Product,
        } for seat in res["seats"]]
        return {
            "status": res["status"],
            "reason": res["reason"],
            "seats": seats,
            "needed_seats": res["needed_seats"],
            "problem_products": Product.browse(res["problem_keys"]),
            "goods_volume_cm3": res["goods_volume"],
            "needed_volume_cm3": res["needed_volume"],
            "largest": box_info(res["largest"]),
            "product_box": Package.browse(res["product_box"]["key"]) if res["product_box"] else Package,
            "product_box_too_small": res["product_box_too_small"],
            "goods_qty": sum(qty_by_product.values()),
            "goods_kinds": list(qty_by_product),
            "seat_limit_kg": seat_limit_kg,
        }

    def _np_pack_message(self, result):
        """Text of the result of _np_pack_order for the manager, False when there is nothing to say."""
        env = self.env

        def dims(values):
            return "×".join(np_utils.format_number(env, d, 1, strip=True) for d in values)

        def cm3(value):
            return formatLang(env, value, digits=0)

        def box_label(package, values):
            # a name that already shows the size ('Коробка 60x40x40 см') is not followed by it again
            if np_utils.name_has_dims(package.name):
                return package.name
            return env._("%(box)s %(dims)s cm", box=package.name, dims=dims(values))   # _() finds no lang here

        def names(products):
            return ", ".join("«%s»" % p.display_name for p in products)

        status = result["status"]
        limit = formatLang(env, const.NP_PACK_FILL_LIMIT * 100, digits=0)
        if status == const.PACK_OK:
            seat = result["seats"][0]
            package = seat["package"]
            if seat["from_product_box"]:
                what = _("The box of the product holds all the goods: %(box)s.",
                         box=box_label(package, seat["dims_cm"]))
            elif seat["group"] == "np":
                what = _("The smallest Nova Poshta box that holds all the goods: %(box)s.",
                         box=box_label(package, seat["dims_cm"]))
            else:
                what = _("The smallest own box that holds all the goods: %(box)s.",
                         box=box_label(package, seat["dims_cm"]))
            parts = [_("Box chosen automatically."), what, _(
                "Filled by volume %(fill)s%% (%(goods)s of %(volume)s cm³, limit %(limit)s%%).",
                fill=formatLang(env, seat["fill"] * 100, digits=0), goods=cm3(seat["goods_volume_cm3"]),
                volume=cm3(seat["box_volume_cm3"]), limit=limit)]
            if result["product_box_too_small"] and result["product_box"]:
                small = result["product_box"]
                qty = np_utils.format_number(env, result["goods_qty"], 3, strip=True)
                if np_utils.name_has_dims(small.name):   # the name already shows the size
                    parts.append(_("The box of the product %(box)s is too small for %(qty)s pcs.",
                                   box=small.name, qty=qty))
                else:
                    small_dims = [np_utils.odoo_length_to_cm(env, small[f])
                                  for f in ("packaging_length", "width", "height")]
                    parts.append(_("The box of the product %(box)s %(dims)s cm is too small for %(qty)s pcs.",
                                   box=small.name, dims=dims(small_dims), qty=qty))
            return " ".join(parts)
        if status == const.PACK_NO_DIMS:
            return _("Could not suggest a box. Fill in the dimensions (length, width, height) of the "
                     "product: %(products)s. The packing cannot be calculated without them.",
                     products=names(result["problem_products"]))
        if status == const.PACK_OK_MULTI:
            return self._np_pack_multi_message(result)
        if status == const.PACK_MULTI_SEAT_POSTOMAT:
            return _("A parcel locker needs one place, and the order needs places: %(count)s. Nova Poshta "
                     "accepts only one place per waybill to a parcel locker. Change the delivery type to "
                     "'Branch' or choose one box by hand.", count=result["needed_seats"])
        if status == const.PACK_NO_FIT and result.get("reason") == const.PACK_REASON_TOO_MANY:
            return _("No box chosen: the goods need more than %(max)s places. Check the dimensions of the "
                     "goods or choose the boxes by hand.", max=const.NP_MAX_SEATS)
        if status == const.PACK_NO_FIT and result.get("reason") == const.PACK_REASON_TOO_HEAVY:
            return _("No box chosen: one item of %(products)s with a box is heavier than one place may be "
                     "(%(limit)s kg).", products=names(result["problem_products"]),
                     limit=np_utils.format_number(env, result["seat_limit_kg"], 2, strip=True))
        if status == const.PACK_NO_FIT:
            largest = result["largest"]
            text = _("No box fits. Own boxes and Nova Poshta boxes were checked. The goods take "
                     "%(goods)s cm³, with the %(limit)s%% limit a box from %(needed)s cm³ is needed, "
                     "and the biggest available is: %(box)s, %(volume)s cm³.",
                     goods=cm3(result["goods_volume_cm3"]), limit=limit,
                     needed=cm3(result["needed_volume_cm3"]),
                     box=box_label(largest["package"], largest["dims_cm"]), volume=cm3(largest["volume_cm3"]))
            if largest["volume_cm3"] >= result["needed_volume_cm3"]:
                text += " " + _("Some goods do not fit by their dimensions or in rows.")
            if result["problem_products"] and len(result["goods_kinds"]) > 1:
                # the goods are split into places: one product that fits no box even alone stops it
                text += " " + _("Even one item of %(products)s fits no box.",
                                products=names(result["problem_products"]))
            return text
        if status == const.PACK_NO_BOXES:
            return _("There is no suitable box: add own boxes in Inventory or mark boxes (Nova Poshta ones "
                     "too) for auto-selection in Package Types.")
        return False

    @api.model
    def _np_cargo_detail_write_vals(self, details):
        """Order values for the rows 'Tires and wheels' [{"kind", "amount"}] (np.cargo.detail.mixin._np_values):
        the rows of the order are replaced; no row: the rows are removed. Also for rows built by the program."""
        return {"np_cargo_detail_ids": self._np_cargo_detail_create_vals(details)}

    def _np_seat_write_vals(self, seats):
        """Order values for these places (np.seat.mixin._np_values() dicts, in order). One rule:

        - two places or more: the place records are replaced by these; the Nova Poshta fields of the
          order hold place 1 (packaging, box, size) and the totals (goods, box and total weight, volume);
        - one place: the place records are removed and the place goes to the fields of the order
          (weights of that place; it holds all the goods);
        - no place: only the place records are removed (the fields stay as the caller wrote them).
        """
        vals = {"np_seat_ids": [Command.clear()]}
        if not seats:
            return vals
        first = seats[0]
        vals.update({
            "np_packaging_kind": first["packaging_kind"],
            "np_package_type_id": first["package"].id,
            "np_length_cm": first["dims_cm"][0], "np_width_cm": first["dims_cm"][1],
            "np_height_cm": first["dims_cm"][2],
            "np_goods_weight": round(sum(s["goods_weight"] for s in seats), 3),
            "np_box_weight": round(sum(s["box_weight"] for s in seats), 3),
            "np_total_weight": round(sum(s["weight"] for s in seats), 3),
            "np_volume": round(sum(d[0] * d[1] * d[2] for d in (s["dims_cm"] for s in seats)) / 1_000_000, 6),
        })
        if len(seats) > 1:
            vals["np_seat_ids"] += [Command.create({
                "sequence": number,
                "np_packaging_kind": seat["packaging_kind"],
                "np_package_type_id": seat["package"].id,
                "np_length_cm": seat["dims_cm"][0], "np_width_cm": seat["dims_cm"][1],
                "np_height_cm": seat["dims_cm"][2],
                "np_goods_weight": seat["goods_weight"], "np_box_weight": seat["box_weight"],
                "np_weight": seat["weight"], "np_is_manual": seat["is_manual"],
                "line_ids": [Command.create({"product_id": product.id, "qty": qty})
                             for product, qty in seat["contents"].items()],
            }) for number, seat in enumerate(seats, 1)]
        return vals

    def _np_pack_multi_message(self, result):
        """Green text of a split into several places: why every place exists and how full it is."""
        env = self.env
        limit = formatLang(env, const.NP_PACK_FILL_LIMIT * 100, digits=0)

        def percent(fill):
            return "%s%%" % formatLang(env, fill * 100, digits=0)

        def split(seats):
            return " + ".join(np_utils.format_number(env, sum(seat["contents"].values()), 3, strip=True)
                              for seat in seats)

        numbered = list(enumerate(result["seats"], 1))
        mixed = [(n, seat) for n, seat in numbered if not seat["separate_product"]]
        separate = {}
        for n, seat in numbered:
            if seat["separate_product"]:
                separate.setdefault(seat["separate_product"], []).append((n, seat))
        parts = [_("The order is split into places automatically: %(count)s.", count=len(numbered))]
        for product, group in separate.items():
            if len(group) == 1:
                parts.append(_("Place %(number)s: «%(product)s» is packed separately.",
                               number=group[0][0], product=product.display_name))
            else:
                parts.append(_("Places %(numbers)s: «%(product)s» is packed separately (%(split)s).",
                               numbers=", ".join(str(n) for n, _seat in group), product=product.display_name,
                               split=split([seat for _n, seat in group])))
        if len(mixed) == 1:
            number, seat = mixed[0]
            parts.append(_(
                "Place %(number)s: the other goods, filled by volume %(fill)s (%(goods)s of %(volume)s cm³, "
                "limit %(limit)s%%).", number=number, fill=percent(seat["fill"]),
                goods=formatLang(env, seat["goods_volume_cm3"], digits=0),
                volume=formatLang(env, seat["box_volume_cm3"], digits=0), limit=limit))
        elif mixed:
            seats = [seat for _n, seat in mixed]
            fills = ", ".join(percent(seat["fill"]) for seat in seats)
            if separate:
                parts.append(_(
                    "Places %(numbers)s: the other goods do not fit one box, so they are put into places: "
                    "%(split)s. Filled %(fills)s (limit %(limit)s%%).",
                    numbers=", ".join(str(n) for n, _seat in mixed), split=split(seats), fills=fills, limit=limit))
            else:
                parts.append(_(
                    "All the goods do not fit one box, so they are put into places: %(split)s. "
                    "Filled %(fills)s (limit %(limit)s%%).", split=split(seats), fills=fills, limit=limit))
        return " ".join(parts)

    def _np_goods_total(self):
        """Order total without delivery and down payment lines, in the order currency.
        The cash on delivery amount and the declared value by default (goods only, never the delivery)."""
        self.ensure_one()
        lines = self.order_line.filtered(
            lambda l: not l.is_delivery and not l.display_type and not l.is_downpayment)
        return sum(lines.mapped("price_total"))

    def _np_cod_amount_is_manual(self):
        """True when the COD amount was typed by hand (or the order is older than the automatic amount)."""
        self.ensure_one()
        auto = self.np_cod_amount_auto
        return not auto or not self.currency_id.is_zero(auto - self.np_cod_amount)

    def _np_cod_follow_goods(self):
        """Before a new waybill: an automatic COD amount becomes the goods total of now (the order may
        have changed after the window). A typed amount is kept. True when the amount was changed."""
        self.ensure_one()
        if not self.np_cod or self._np_cod_amount_is_manual():
            return False
        goods = self.currency_id.round(self._np_goods_total())
        if self.currency_id.is_zero(goods - self.np_cod_amount):
            return False
        vals = {"np_cod_amount": goods, "np_cod_amount_auto": goods}
        # the declared value the window filled in (the same old goods total) follows too: NP refuses
        # a declared value below the cash on delivery amount
        if self.currency_id.is_zero(self.np_declared_value - self.np_cod_amount_auto):
            vals["np_declared_value"] = goods
        # sudo: the waybill is created by the warehouse user, who may not write sales orders
        self.sudo().write(vals)
        return True

    def _np_has_data(self):
        self.ensure_one()
        return bool(self.np_city_id or self.np_recipient_last_name)
