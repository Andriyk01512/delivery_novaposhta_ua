import json
import logging
import re

from markupsafe import Markup, escape

from odoo import api, fields, models, _
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tools import SQL
from odoo.tools.misc import formatLang

from . import np_constants as const
from . import np_utils
from .np_api_client import NpApiError, NpNetworkError

_logger = logging.getLogger(__name__)


class NpUpdateUnclear(UserError):
    """InternetDocument.update gave no clear answer and the check could not tell the result:
    the waybill in NP may differ from Odoo. Odoo data stays as it was."""


class NpUpdateRefused(UserError):
    """NP answered InternetDocument.update with a refusal (the text is built by _np_update_refusal)."""


class NpDocumentPrinted(NpUpdateRefused):
    """NP refused InternetDocument.update for good: "Document is already printed" or another code of
    const.UPDATE_BLOCKING_CODES. The caller marks the waybill as not editable
    (stock.picking.np_edit_blocked) after the savepoint of the request is rolled back."""


class DeliveryCarrier(models.Model):
    _inherit = "delivery.carrier"

    delivery_type = fields.Selection(
        selection_add=[("novaposhta", "Nova Poshta")],
        # uninstall: the method stays as a fixed price of 0, archived (it must not offer free delivery)
        ondelete={"novaposhta": lambda recs: recs.write({"delivery_type": "fixed", "fixed_price": 0.0,
                                                        "active": False})},
    )

    # Connection. Test/production switch is the standard `prod_environment` field.
    np_api_key_test = fields.Char(
        string="API key (test)", groups="base.group_system", copy=False,
        help="Key used with the emulator while 'Environment' is not in production.",
    )
    np_api_key_prod = fields.Char(
        string="API key (production)", groups="base.group_system", copy=False,
        help="Key used with the real Nova Poshta API when 'Environment' is production.",
    )
    np_emulator_url = fields.Char(
        string="Emulator address", groups="base.group_system", copy=False,
        default=lambda self: const.EMULATOR_URL_DEFAULT,
        help="Address (https://host) of the emulator used while 'Environment' is not in production; empty = "
             "the default emulator. The emulator is a third-party service, not Nova Poshta: use its test key "
             "and invented recipients only, never real customer data.",
    )

    # Sender
    np_sender_ref = fields.Char(string="Sender counterparty Ref", copy=False)
    np_sender_contact_ref = fields.Char(string="Sender contact person Ref", copy=False)
    np_sender_phone = fields.Char(string="Sender phone", help="Format +380XXXXXXXXX")
    np_sender_counterparty_id = fields.Many2one(
        "np.counterparty", string="Sender", copy=False,
        domain="[('carrier_id', '=', id)]")
    np_sender_contact_id = fields.Many2one(
        "np.contact.person", string="Sender contact person", copy=False,
        domain="[('counterparty_id', '=', np_sender_counterparty_id)]")
    np_sender_city_id = fields.Many2one("np.city", string="Sender city", copy=False)
    np_sender_kind = fields.Selection(
        const.SENDER_KINDS, string="Send from", default="branch", required=True,
        help="Where the parcels are handed in to Nova Poshta: a branch or a parcel locker. From a parcel "
             "locker NP accepts only 'Parcel' and 'Documents', one place up to 20 kg and 60 x 40 x 30 cm, "
             "declared value up to 10000 UAH.")
    np_sender_warehouse_id = fields.Many2one(
        "np.warehouse", string="Sender branch / parcel locker", copy=False,
        domain="[('city_id', '=', np_sender_city_id)]")
    # Other points the manager may choose in the shipping window ('From saved points'); the point above
    # stays the default one.
    np_sender_extra_point_ids = fields.Many2many(
        "np.warehouse", "np_carrier_sender_point_rel", "carrier_id", "warehouse_id",
        string="Additional sender points", copy=False,
        help="Branches and parcel lockers that can be chosen instead of the default point in the shipping "
             "window ('From saved points').")
    # Only to look up an additional point (city first, like the default point); not stored.
    np_sender_extra_city_id = fields.Many2one(
        "np.city", string="City of the point to add", compute="_compute_np_sender_extra_city",
        readonly=False)

    # Defaults
    np_cargo_type = fields.Selection(const.CARGO_TYPES, string="Cargo type", default="Parcel")
    np_payer_type = fields.Selection(
        const.PAYER_TYPES, string="Delivery payer", default="Recipient",
        help="Recipient: the customer pays Nova Poshta on receipt, the order delivery line is 0. "
             "Otherwise the Nova Poshta price (plus margin) goes to the order delivery line.")
    np_backward_payer_type = fields.Selection(
        const.BACKWARD_PAYER_TYPES, string="COD fee payer", default="Recipient",
        help="Who pays the Nova Poshta fee for the cash on delivery money transfer. "
             "Sender: the fee is added to the order delivery line.")
    np_payment_method = fields.Selection(const.PAYMENT_METHODS, string="Payment form", default="Cash")
    np_label_format = fields.Selection(const.LABEL_FORMATS, string="Label format", default="pdf_100x100")
    np_min_weight = fields.Float(
        string="Minimum weight", default=0.1,
        help="Used when products have no weight set (in the weight unit of the database).",
    )
    np_box_priority = fields.Selection(
        const.BOX_PRIORITIES, string="Box priority", default="own_first", required=True,
        help="Which boxes the \"Add shipping method\" window tries first when it suggests a box: the "
             "smallest box of that group that holds all the goods; if none fits, the other group.")

    # Options
    np_declared_value_from_order = fields.Boolean(
        string="Declared value = order total", default=True)
    np_cod_default = fields.Boolean(string="Cash on delivery by default")
    # On by default for new delivery methods since 19.0.1.52.0; existing ones keep their value (no migration).
    np_allow_edit = fields.Boolean(
        string="Allow editing waybills", default=True,
        help="Shows 'Change waybill' in the order and the transfer (InternetDocument.update) while the "
             "waybill is not printed and not handed over.")

    np_write_commitment_date = fields.Boolean(
        string="Write the NP delivery date to the order's Delivery Date",
        help="Puts the planned delivery time of Nova Poshta into 'Delivery Date' of the sales order when "
             "the waybill status is updated. A date typed by hand is never overwritten; the deadlines "
             "of the transfers are not moved. The customer sees this date on the order and in the portal.")

    # Blue hints of the windows and forms (see np.hints.mixin)
    np_show_hints = fields.Boolean(
        string="Show hints", default=True,
        help="Blue informational hints of Nova Poshta. Warnings and errors are always shown.")

    np_send_order_number = fields.Boolean(
        string="Send order number in waybill",
        help="Puts the sales order number into the waybill (InfoRegClientBarcodes) when it is created "
             "and changed, to find the waybill by the order number in the Nova Poshta account. Off by "
             "default: the field is not confirmed on the real API yet. A number longer than 36 "
             "characters, with a comma or control characters is not sent (and not cut).")

    @api.constrains("np_emulator_url")
    def _check_np_emulator_url(self):
        for carrier in self.sudo():
            if carrier.np_emulator_url and not np_utils.is_plain_https_url(carrier.np_emulator_url):
                raise ValidationError(_(
                    "The emulator address must be https://host (no path, no login), e.g. %s.",
                    const.EMULATOR_URL_DEFAULT))

    def _np_emulator_base(self):
        """https://host of the emulator of this delivery method, without the trailing slash."""
        self.ensure_one()
        return (self.sudo().np_emulator_url or const.EMULATOR_URL_DEFAULT).strip().rstrip("/")

    @api.constrains("np_sender_phone")
    def _check_np_sender_phone(self):
        for carrier in self.filtered("np_sender_phone"):
            if not np_utils.normalize_phone(carrier.np_sender_phone):
                raise ValidationError(_("Phone must have the format +380XXXXXXXXX (10 digits after +38)."))

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get("np_sender_phone"):
                vals["np_sender_phone"] = np_utils.normalize_phone(vals["np_sender_phone"]) or vals["np_sender_phone"]
        return super().create(vals_list)

    def write(self, vals):
        if vals.get("np_sender_phone"):
            vals["np_sender_phone"] = np_utils.normalize_phone(vals["np_sender_phone"]) or vals["np_sender_phone"]
        return super().write(vals)

    @api.onchange("np_sender_counterparty_id")
    def _onchange_np_sender_counterparty(self):
        cp = self.np_sender_counterparty_id
        self.np_sender_ref = cp.ref or False
        contacts = cp.contact_ids
        self.np_sender_contact_id = contacts[0] if len(contacts) == 1 else False
        self.np_sender_contact_ref = self.np_sender_contact_id.ref or False

    @api.onchange("np_sender_city_id")
    def _onchange_np_sender_city(self):
        if self.np_sender_warehouse_id.city_id != self.np_sender_city_id:
            self.np_sender_warehouse_id = False

    @api.onchange("np_sender_kind")
    def _onchange_np_sender_kind(self):
        if self.np_sender_warehouse_id and self.np_sender_warehouse_id.kind != self.np_sender_kind:
            self.np_sender_warehouse_id = False

    def _compute_np_sender_extra_city(self):
        for carrier in self:
            carrier.np_sender_extra_city_id = carrier.np_sender_extra_city_id or carrier.np_sender_city_id

    def _np_sender_points(self):
        """Points of the list 'From saved points' of the shipping window: the default point, then the
        additional ones (only branches and parcel locker of the data mode of this carrier)."""
        self.ensure_one()
        points = self.np_sender_warehouse_id | self.np_sender_extra_point_ids
        return points.filtered(lambda p: p.kind in ("branch", "postomat")
                               and bool(p.prod_environment) == bool(self.prod_environment))

    def _np_sender_point(self, payload=None):
        """The branch / parcel locker where the parcel is handed in: the setting of the delivery method, or,
        with the stored request of a waybill (`payload`), the point of that waybill (its SenderAddress in
        the directory of the same mode; empty when it is not in the directory any more)."""
        self.ensure_one()
        if payload is None:
            return self.np_sender_warehouse_id
        ref = payload.get("SenderAddress")
        if not ref:
            return self.env["np.warehouse"]
        return self.env["np.warehouse"].search(
            [("ref", "=", ref), ("prod_environment", "=", bool(self.prod_environment))], limit=1)

    def _np_sender_postomat(self, payload=None):
        """True when the parcel is handed in at a parcel locker (rules of sending from a parcel locker).

        Without `payload`: the setting of the delivery method. With the stored request of a waybill: the
        point of that waybill, so a created waybill is checked by its own point, not by the current setting.
        """
        self.ensure_one()
        if payload is None:
            return self.np_sender_kind == "postomat"
        return self._np_sender_point(payload).kind == "postomat"

    @api.onchange("np_sender_contact_id")
    def _onchange_np_sender_contact(self):
        self.np_sender_contact_ref = self.np_sender_contact_id.ref or False

    def _np_store_counterparty(self, ref, name):
        """Create or update the cached counterparty of this carrier."""
        self.ensure_one()
        Counterparty = self.env["np.counterparty"].sudo()
        rec = Counterparty.search([("carrier_id", "=", self.id), ("ref", "=", ref)], limit=1)
        if rec:
            rec.name = name
            return rec
        return Counterparty.create({"carrier_id": self.id, "ref": ref, "name": name})

    def _np_store_contact(self, counterparty, ref, name):
        Contact = self.env["np.contact.person"].sudo()
        rec = Contact.search([("counterparty_id", "=", counterparty.id), ("ref", "=", ref)], limit=1)
        if rec:
            rec.name = name
            return rec
        return Contact.create({"counterparty_id": counterparty.id, "ref": ref, "name": name})

    def action_np_refresh_sender(self):
        """Re-read sender counterparties and their contact persons from Nova Poshta."""
        self.ensure_one()
        self._np_check_settings_access()
        client = self.env["np.api.client"]
        items = client.call(self, "Counterparty", "getCounterparties",
                            {"CounterpartyProperty": "Sender"})
        count = 0
        for item in items:
            if not item.get("Ref"):
                continue
            name = item.get("Description") or item.get("CounterpartyFullName") or item["Ref"]
            counterparty = self._np_store_counterparty(item["Ref"], name)
            contacts = client.call(self, "Counterparty", "getCounterpartyContactPersons",
                                   {"Ref": item["Ref"]})
            for contact in contacts:
                if contact.get("Ref"):
                    self._np_store_contact(
                        counterparty, contact["Ref"],
                        contact.get("Description") or contact["Ref"])
            count += 1
        if count == 1 and not self.np_sender_counterparty_id:
            # Only one choice: select it (with its contact, if it is also the only one).
            counterparty = self.env["np.counterparty"].sudo().search(
                [("carrier_id", "=", self.id)], limit=1)
            self.np_sender_counterparty_id = counterparty
            self.np_sender_ref = counterparty.ref
            if len(counterparty.contact_ids) == 1:
                self.np_sender_contact_id = counterparty.contact_ids
                self.np_sender_contact_ref = counterparty.contact_ids.ref
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": _("Nova Poshta"),
                "message": _("Senders updated from Nova Poshta: %s.", count),
                "type": "success" if count else "warning",
                "sticky": False,
            },
        }

    def action_np_create_sender(self):
        """Open the form that creates a sender counterparty (and its contact person) in NP."""
        self.ensure_one()
        self._np_check_settings_access()
        return {
            "type": "ir.actions.act_window",
            "name": _("Create sender"),
            "res_model": "np.sender.wizard",
            "view_mode": "form",
            "target": "new",
            "context": {
                "default_carrier_id": self.id,
                "default_phone": self.np_sender_phone,
                "np_force_new_sender": bool(self.np_sender_ref),
            },
        }

    def action_np_load_packages(self):
        """Load Nova Poshta package types (Common.getPackList) into stock.package.type, no duplicates."""
        self.ensure_one()
        self._np_check_settings_access()
        items = self.env["np.api.client"].call(self, "Common", "getPackList")
        Package = self.env["stock.package.type"]
        env_flag = bool(self.prod_environment)
        created = updated = 0
        for item in items:
            ref = item.get("Ref")
            if not ref:
                continue
            # Emulator sends meters, production millimeters: normalize per package.
            mm = np_utils.np_dims_to_mm(item.get("Length"), item.get("Width"), item.get("Height"))
            vals = {
                "name": item.get("Description") or ref,
                "packaging_length": np_utils.mm_to_odoo_length(self.env, mm[0]),
                "width": np_utils.mm_to_odoo_length(self.env, mm[1]),
                "height": np_utils.mm_to_odoo_length(self.env, mm[2]),
            }
            package = Package.search([("np_pack_ref", "=", ref), ("np_prod_environment", "=", env_flag)], limit=1)
            if package:
                # Weights and the auto-selection mark set by the user are never touched.
                changed = {k: v for k, v in vals.items() if package[k] != v}
                if changed:
                    package.write(changed)
                    updated += 1
            else:
                Package.create(dict(
                    vals, package_carrier_type="novaposhta", np_pack_ref=ref,
                    np_prod_environment=env_flag, shipper_package_code=ref, np_autopack=False))
                created += 1
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": _("Nova Poshta"),
                "message": _("Packages loaded: %(created)s new, %(updated)s updated.",
                             created=created, updated=updated),
                "type": "success",
                "sticky": False,
            },
        }

    def action_np_load_tires_wheels(self):
        """Load tires and wheels (Common.getTiresWheelsList) used by 'Tires and wheels'.

        The directory may be missing on the emulator: every failure is shown as a message.
        """
        self.ensure_one()
        self._np_check_settings_access()
        Description = self.env["np.tires.wheels"]
        try:
            items = Description._np_fetch(self, "")
        except UserError as e:
            return self._np_notification(_(
                "Tires and wheels were not loaded: %(error)s. The directory may be unavailable "
                "in this mode (for example on the emulator). Check the key and the mode, "
                "or try again later.", error=e.args[0]), "warning")
        items = [i for i in items if isinstance(i, dict) and i.get("Ref")]
        if not items:
            return self._np_notification(_(
                "Nova Poshta returned no tires or wheels. The directory may be unavailable "
                "in this mode (for example on the emulator)."), "warning")
        count = len(Description._np_upsert(self, items))
        return self._np_notification(_("Tires and wheels loaded: %s.", count), "success")

    def action_np_load_warehouse_types(self):
        """Load the types of branches (Address.getWarehouseTypes): they tell a branch from a parcel locker."""
        self.ensure_one()
        self._np_check_settings_access()
        Type = self.env["np.warehouse.type"]
        try:
            items = Type._np_fetch(self, "")
        except UserError as e:
            return self._np_notification(_(
                "Branch types were not loaded: %(error)s. Without them the class of a branch "
                "is found by its other fields (this is normal on the emulator).",
                error=e.args[0]), "warning")
        items = [i for i in items if isinstance(i, dict) and i.get("Ref")]
        if not items:
            return self._np_notification(_("Nova Poshta returned no branch types."), "warning")
        count = len(Type._np_upsert(self, items))
        return self._np_notification(_("Branch types loaded: %s.", count), "success")

    def _np_check_settings_access(self):
        """The buttons of the tab 'Nova Poshta settings' (administrators only) use the API key of the method and
        write the caches: refused to other users, also when called by RPC."""
        if not self.env.su and not self.env.user.has_group("base.group_system"):
            raise AccessError(_("Only administrators can use the Nova Poshta settings of a delivery method."))

    def _np_notification(self, message, kind):
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {"title": _("Nova Poshta"), "message": message, "type": kind, "sticky": kind != "success"},
        }

    def action_np_test_connection(self):
        """Safe read-only request to check the key and the selected environment."""
        self.ensure_one()
        self._np_check_settings_access()
        packs = self.env["np.api.client"].call(self, "Common", "getPackList")
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": _("Nova Poshta"),
                "message": _("Connection is OK (%s package types received).", len(packs)),
                "type": "success",
                "sticky": False,
            },
        }

    def _np_currency_warning(self, order):
        """Text if hryvnia prices cannot be converted into the order currency reliably, else False.

        Without a UAH currency, an active UAH or a rate, Odoo converts 1:1 without any notice,
        so the customer would see a wrong price.
        """
        uah = self.env["res.currency"].with_context(active_test=False).search([("name", "=", "UAH")], limit=1)
        currency = order.currency_id
        if uah == currency:
            return False
        if not uah:
            return _("The currency UAH does not exist in this database: Nova Poshta prices (hryvnia) "
                     "are shown in %s without conversion. Add the currency UAH and its rate.", currency.name)
        if not uah.active:
            return _("The currency UAH is not active: Nova Poshta prices (hryvnia) may be shown in %s "
                     "without correct conversion. Activate UAH and set its rate.", currency.name)
        company = order.company_id
        for cur in (uah, currency):
            if cur == company.currency_id:
                continue
            if not cur.rate_ids.filtered(lambda r: r.company_id in (company, self.env["res.company"])):
                return _("There is no exchange rate for %(currency)s: Nova Poshta prices are converted "
                         "1:1 into %(order_currency)s. Set the rate.",
                         currency=cur.name, order_currency=currency.name)
        return False

    def _np_to_order_currency(self, order, amount_uah):
        """Convert an amount in hryvnia (all NP prices) into the order currency."""
        uah = self.env["res.currency"].with_context(active_test=False).search([("name", "=", "UAH")], limit=1)
        if not uah or uah == order.currency_id:
            return amount_uah
        return uah._convert(amount_uah, order.currency_id, order.company_id,
                            order.date_order or fields.Date.today())

    def _np_from_order_currency(self, order, amount):
        uah = self.env["res.currency"].with_context(active_test=False).search([("name", "=", "UAH")], limit=1)
        if not uah or uah == order.currency_id:
            return amount
        return order.currency_id._convert(amount, uah, order.company_id,
                                          order.date_order or fields.Date.today())

    def _np_price_props(self, order, vals):
        """methodProperties of InternetDocument.getDocumentPrice (see emulator probes)."""
        self.ensure_one()
        sender_city = vals.get("sender_city_ref") or self.np_sender_city_id.ref
        if not sender_city:
            raise UserError(_("Set the sender city in the delivery method '%s'.", self.name))
        if not vals.get("city_ref"):
            raise UserError(_("Choose the recipient city."))
        if vals["weight_kg"] <= 0:
            raise UserError(_("Weight must be greater than zero."))
        cargo_type = vals.get("cargo_type") or self.np_cargo_type or "Parcel"
        for number, seat in enumerate(self._np_seat_inputs(vals, cargo_type), 1):
            if seat["weight_kg"] <= 0:
                raise UserError(_("Place %s: the weight must be greater than zero.", number))
            if seat["volume_m3"] > np_utils.MAX_SIDE_M ** 3:
                raise UserError(_(
                    "The volume %(volume)g m³ is unrealistic. Check the box dimensions and the volume field.",
                    volume=seat["volume_m3"]))
            dims_m = [d / 100.0 for d in seat["dims_cm"]]
            if max(dims_m) > np_utils.MAX_SIDE_M:
                raise UserError(_(
                    "The box has unrealistic dimensions (%(dims)s m). Check the package type "
                    "dimensions (Inventory > Configuration > Package types) and reload the packages.",
                    dims=" × ".join("%g" % d for d in dims_m)))
        seats, weight_kg = self._np_seats(vals, cargo_type)
        props = {
            "CitySender": sender_city,
            "CityRecipient": vals["city_ref"],
            "Weight": "%.3f" % weight_kg,
            "ServiceType": "WarehouseDoors" if vals["kind"] == "address" else "WarehouseWarehouse",
            # a whole number of hryvnia, rounded up; empty would mean NP's own minimum (300.01)
            "Cost": "%d" % self._np_declared_cost(order, vals),
            "CargoType": cargo_type,
            "SeatsAmount": "%d" % len(seats),
            "OptionsSeat": seats,
        }
        if cargo_type == "TiresWheels" and vals.get("cargo_details"):
            props["CargoDetails"] = vals["cargo_details"]
        if vals["cod"]:
            # Field name of the amount is not proven on the emulator (see NOTES).
            props["RedeliveryCalculate"] = {
                "CargoType": "Money",
                "Amount": "%d" % self._np_cod_amount_uah(order, vals["cod_amount"]),
            }
        return props

    @api.model
    def _np_seat_inputs(self, vals, cargo_type):
        """Places of the request as plain values: several for 'Parcels and cargo' and 'Pallets' with places
        (vals["seats"]), otherwise the one place of vals (Documents, Tires and wheels)."""
        if cargo_type in const.CARGO_TYPES_SEATS and vals.get("seats"):
            return vals["seats"]
        return [{"weight_kg": vals["weight_kg"], "dims_cm": vals["dims_cm"], "volume_m3": vals["volume_m3"],
                 "pack_ref": vals["pack_ref"]}]

    def _np_seats(self, vals, cargo_type):
        """(OptionsSeat, weight of the waybill in kg). Every place weighs at least the NP minimum (0.1 kg);
        the weight of the waybill is the sum of its places (one place: its weight, as before)."""
        seats = [self._np_seat(dict(vals, dims_cm=seat["dims_cm"], volume_m3=seat["volume_m3"],
                                    pack_ref=seat["pack_ref"]),
                               cargo_type, max(seat["weight_kg"], const.MIN_WEIGHT_KG))
                 for seat in self._np_seat_inputs(vals, cargo_type)]
        return seats, round(sum(float(seat["weight"]) for seat in seats), 3)

    def _np_seat(self, vals, cargo_type, weight_kg):
        """One seat of OptionsSeat (weight, dimensions in cm, volume, NP packaging)."""
        seat = {"weight": "%.3f" % weight_kg}
        length, width, height = vals["dims_cm"]
        if length and width and height:
            seat.update({
                "volumetricLength": "%g" % length, "volumetricWidth": "%g" % width,
                "volumetricHeight": "%g" % height,
            })
        if vals["volume_m3"]:
            seat["volumetricVolume"] = "%.6f" % vals["volume_m3"]
        if vals["pack_ref"] and cargo_type not in const.CARGO_TYPES_NO_PACK:
            seat["packRef"] = vals["pack_ref"]
        return seat

    def _np_declared_cost(self, order, vals):
        """Declared value (Cost) in whole hryvnia: typed on the order, else the rule of the carrier."""
        declared = 0.0
        if vals.get("declared"):
            # Typed in the wizard (or saved on the order), order currency
            declared = self._np_from_order_currency(order, vals["declared"])
        elif self.np_declared_value_from_order:
            declared = self._np_from_order_currency(order, order._np_goods_total())
        return np_utils.declared_cost(declared)

    def _np_cod_amount_uah(self, order, amount):
        """Cash on delivery amount for NP: whole hryvnia, at least 1."""
        return max(1, round(self._np_from_order_currency(order, amount)))

    def _np_order_waybill_values(self, order, source=None):
        """What a waybill created now from the order would hold, keyed like the request.

        Same code as InternetDocument.save (weight, declared value, payer, seat), but no network
        and no errors: used to compare the order with a waybill that already exists.
        Extra keys: `address` (bool), `address_data` (_np_address_data, for an address), `cod` (amount text
        or False), `return_docs` (the Documents element or False), `seat` (OptionsSeat[0]), `seats` (the whole OptionsSeat).
        `source` holds the Nova Poshta fields (np.shipment.mixin), by default the order itself;
        the "Update shipping cost" window passes itself to compare what is typed in it.
        """
        self.ensure_one()
        src = source if source is not None else order
        vals = src._np_rate_values()
        cargo_type = vals.get("cargo_type") or self.np_cargo_type or "Parcel"
        seats, weight_kg = self._np_seats(vals, cargo_type)
        payer, _backward = self._np_payers(vals)
        phone = np_utils.normalize_phone(src.np_recipient_phone)
        address = src.np_delivery_kind == "address"
        return {
            "Weight": "%.3f" % weight_kg,
            "Cost": "%d" % self._np_declared_cost(order, vals),
            "RecipientsPhone": phone[1:] if phone else (src.np_recipient_phone or ""),
            "PayerType": payer,
            "CityRecipient": src.np_city_id.ref or "",
            "RecipientAddress": "" if address else (src.np_warehouse_id.ref or ""),
            "address_data": self._np_address_data(src) if address else None,
            "CargoType": cargo_type,
            "CargoDetails": vals.get("cargo_details") if cargo_type == "TiresWheels" else [],
            "SenderAddress": (src._np_sender_point() or self.np_sender_warehouse_id).ref or "",
            "address": address,
            "cod": "%d" % self._np_cod_amount_uah(order, src.np_cod_amount) if src.np_cod else False,
            # the Documents element the waybill would get (False: none); the first waybill only
            "return_docs": (np_utils.return_docs_item(src.np_return_docs_payer, src.np_return_docs_description)
                            if src.np_return_docs else False),
            "seat": seats[0],
            "seats": seats,
        }

    # ---- Provider methods ----
    def novaposhta_rate_shipment(self, order):
        """Price of the shipment (without margin: the standard rate_shipment adds it).

        The data comes from the wizard (context `np_rate_values`) or, without it, from the order.
        Besides the standard keys the result has `np_breakdown` (order currency).
        rate_shipment() does not catch exceptions (it is also called from onchanges),
        so errors are returned in the standard dict.
        """
        self.ensure_one()
        vals = self.env.context.get("np_rate_values") or order._np_rate_values()
        try:
            data = self.env["np.api.client"].call(
                self, "InternetDocument", "getDocumentPrice", self._np_price_props(order, vals))
        except UserError as e:
            return {"success": False, "price": 0.0, "warning_message": False, "error_message": str(e.args[0])}
        if not data:
            return {"success": False, "price": 0.0, "warning_message": False,
                    "error_message": _("Nova Poshta returned no price for this shipment.")}
        row = data[0]
        try:
            delivery = float(row.get("Cost") or 0)
            pack = float(row.get("CostPack") or 0)
            cod = float(row.get("CostRedelivery") or 0) if vals["cod"] else 0.0
        except (TypeError, ValueError):
            return {"success": False, "price": 0.0, "warning_message": False,
                    "error_message": _("Nova Poshta returned an unreadable price.")}
        convert = lambda amount: order.currency_id.round(self._np_to_order_currency(order, amount))
        breakdown = {"delivery": convert(delivery), "pack": convert(pack), "cod": convert(cod)}
        billed = self._np_billed_amount(breakdown, vals)
        return {
            "success": True,
            "price": billed,
            "warning_message": self._np_currency_warning(order),
            "error_message": False,
            "np_breakdown": breakdown,
            # NP part of the delivery line, before margin (the rest the recipient pays NP directly)
            "np_billed": billed,
            # Delivery + packaging in hryvnia: what the recipient pays NP when the payer is Recipient
            "np_delivery_uah": delivery + pack,
        }

    def _np_payers(self, vals):
        """(delivery payer, COD fee payer): from the order/wizard, else the carrier defaults."""
        self.ensure_one()
        payer = vals.get("payer") or self.np_payer_type or "Recipient"
        backward = vals.get("backward_payer") or self.np_backward_payer_type or "Recipient"
        return payer, backward

    def _np_billed_amount(self, breakdown, vals):
        """Part of the NP price that goes to the order delivery line (see SPEC §6).

        Delivery and packaging: unless the recipient pays NP on receipt.
        COD fee: only when the sender pays it.
        """
        payer, backward = self._np_payers(vals)
        billed = 0.0
        if payer != "Recipient":
            billed += breakdown["delivery"] + breakdown["pack"]
        if backward == "Sender":
            billed += breakdown["cod"]
        return billed

    def _apply_margins(self, price, order=False):
        """Nothing billed -> nothing: the core adds the fixed margin even to 0 (also to the waybill price)."""
        if self.delivery_type == "novaposhta" and not float(price or 0.0):
            return 0.0
        return super()._apply_margins(price, order)

    def rate_shipment(self, order):
        """Nothing billed by NP -> the delivery line is 0 (the core adds a fixed margin even to 0)."""
        res = super().rate_shipment(order)
        if (self.delivery_type == "novaposhta" and res.get("success") and "np_billed" in res
                and order.currency_id.is_zero(res["np_billed"])):
            res["price"] = res["carrier_price"] = 0.0
        return res

    def novaposhta_send_shipping(self, pickings):
        """Create one waybill (InternetDocument.save) per picking.

        Called by stock_delivery after the picking is validated (only when the operation type
        has 'Generate Shipping Labels'). A UserError here rolls the validation back.
        """
        self.ensure_one()
        return [self._np_send_one(picking) for picking in pickings]

    def _np_send_one(self, picking):
        order = picking.sale_id
        if picking.np_ttn_number:
            # Idempotent: never create a second waybill for the same picking.
            return {"exact_price": self._np_exact_price(order, picking),
                    "tracking_number": picking.np_ttn_number}
        self._np_check_sender()
        if not order or not order._np_has_data():
            raise UserError(_(
                "Transfer %s has no Nova Poshta data. Fill it in the sales order "
                "('Add shipping' window).", picking.name))
        missing = order._np_missing_fields()
        if missing:
            raise UserError(_("Fill in the Nova Poshta fields of order %(order)s: %(fields)s.",
                              order=order.name, fields=", ".join(missing)))
        blockers = order._np_send_blockers()
        if blockers:
            raise UserError(_("The waybill of order %(order)s cannot be created:\n%(problems)s",
                              order=order.name, problems="\n".join(blockers)))
        # partial shipment: the cash on delivery goes with the first live waybill of the order only
        cod_elsewhere = order._np_cod_picking(exclude=picking)
        if not cod_elsewhere and order._np_cod_follow_goods():
            picking.message_post(body=_(
                "The cash on delivery amount follows the goods total of the order: %s.",
                formatLang(self.env, order.np_cod_amount, currency_obj=order.currency_id)))
        # Two validations of the same transfer at once (double click, two users): the second one waits here
        # (NOWAIT: Odoo retries the request) and then finds the number instead of creating a second waybill.
        self.env.cr.execute(SQL("SELECT id FROM stock_picking WHERE id = %s FOR UPDATE NOWAIT", picking.id))
        client = self.env["np.api.client"]
        recipient_ref, contact_ref, organization = self._np_create_recipient(order)
        # the address belongs to the recipient counterparty: a new one for each new waybill
        address = self._np_create_address(order, recipient_ref) if order.np_delivery_kind == "address" else None
        props = self._np_document_props(picking, order, recipient_ref, contact_ref,
                                        address_ref=address and address["ref"])
        self._np_check_declared_vs_cod(props)
        _number, problem = self._np_order_number(order)
        data = client.call(self, "InternetDocument", "save", props)
        row = data[0] if data else {}
        number, doc_ref = row.get("IntDocNumber"), row.get("Ref")
        if not number or not doc_ref:
            raise UserError(_("Nova Poshta did not return the waybill number."))
        # From here NP has the waybill: if Odoo rolls back, delete it in NP (see NOTES, orphan waybill).
        _logger.info("NP waybill %s (Ref %s) created for %s", number, doc_ref, picking.name)
        self.env.cr.postrollback.add(client._np_orphan_cleanup(self, doc_ref, number))
        if problem:
            picking.message_post(body=_("The order number was not sent in the waybill: %s.", problem))
        with_cod = np_utils.backward_item(props, "Money") is not False
        if order.np_cod and not with_cod:
            picking.message_post(body=_(
                "Cash on delivery went with the first waybill of the order (%s): this waybill is made without it.",
                cod_elsewhere.np_ttn_number))
        cost = np_utils.parse_cost(row.get("CostOnSite"))
        picking.write({
            "np_ttn_number": number,
            # What was sent to NP: InternetDocument.update starts from it, not from the (changeable) order
            "np_doc_payload": json.dumps(props, ensure_ascii=False, sort_keys=True),
            "np_doc_address": json.dumps(address, ensure_ascii=False, sort_keys=True) if address else False,
            "np_ttn_ref": doc_ref,
            "np_state": "created",
            "np_edit_blocked": False,   # a new waybill: what NP said about the old one does not count
            # a new waybill starts over: drop code, text and "final" flag of the cancelled one
            "np_status_code": False,
            "np_status_text": False,
            "np_status_final": False,
            "np_status_changed": fields.Datetime.now(),
            "np_cod_state": "pending" if with_cod else "none",
            "np_cod_gm_status": False,
            "np_cod_gm_amount": 0.0,
            "np_cost_on_site": cost,
            # Fee comes from the saved order calculation: whether CostOnSite includes it is unknown
            "np_cod_fee": (self._np_from_order_currency(order, order.np_cod_fee) if with_cod else 0.0),
            "np_estimated_date": np_utils.parse_np_date(row.get("EstimatedDeliveryDate")),
            "np_scheduled_delivery": False,   # the time comes with the first status update
            "np_status_date": fields.Datetime.now(),
        })
        if order._np_is_org():
            order._np_set_org_info(organization)
        return {"exact_price": self._np_exact_price(order, picking), "tracking_number": number}

    def _np_exact_price(self, order, picking):
        """Price of the waybill for the core (picking.carrier_price; with the invoice policy 'Real cost' it
        goes to the order delivery line). Same rule as the rate (_np_billed_amount, SPEC §6а): the delivery
        (CostOnSite) unless the recipient pays NP, plus the COD fee when the sender pays it. Before
        19.0.1.43.1 it was always CostOnSite, also when the recipient pays NP on receipt."""
        if not order:
            return picking.np_cost_on_site
        payer, backward = self._np_payers(order._np_rate_values())
        amount = picking.np_cost_on_site if payer != "Recipient" else 0.0
        if backward == "Sender":
            amount += picking.np_cod_fee   # 0 for a waybill without cash on delivery (partial shipment)
        return self._np_to_order_currency(order, amount)

    def _np_check_sender(self):
        missing = [self._fields[name].get_description(self.env)["string"] for name in (
            "np_sender_ref", "np_sender_contact_ref", "np_sender_phone",
            "np_sender_city_id", "np_sender_warehouse_id") if not self[name]]
        if missing:
            raise UserError(_("Fill in the sender of the delivery method '%(name)s': %(fields)s.",
                              name=self.name, fields=", ".join(missing)))
        if self.np_sender_warehouse_id.kind != self.np_sender_kind:
            if self.np_sender_kind == "postomat":
                raise UserError(_(
                    "The delivery method '%(name)s' sends from a parcel locker, but '%(point)s' is not a parcel "
                    "locker. Choose the parcel locker of the sender again.",
                    name=self.name, point=self.np_sender_warehouse_id.display_name))
            raise UserError(_(
                "The delivery method '%(name)s' sends from a branch, but '%(point)s' is not a branch. "
                "Choose the branch of the sender again.",
                name=self.name, point=self.np_sender_warehouse_id.display_name))

    def _np_create_recipient(self, order):
        """Counterparty.save (Recipient) -> (counterparty Ref, contact person Ref, organization).

        `order`: the record with the recipient fields (the order, or the window for a changed recipient).
        `organization`: {} for a private person, else {"name", "ownership"} as Nova Poshta gave them.
        NP may return an existing counterparty for the same person; duplicates are possible (NOTES).
        """
        if order._np_is_org():
            return self._np_create_org_recipient(order)
        data = self.env["np.api.client"].call(self, "Counterparty", "save", {
            "FirstName": order.np_recipient_first_name,
            "MiddleName": order.np_recipient_middle_name or "",
            "LastName": order.np_recipient_last_name,
            "Phone": np_utils.phone_for_api(order.np_recipient_phone),
            "Email": "",
            "CounterpartyType": const.RECIPIENT_PERSON,
            "CounterpartyProperty": "Recipient",
        })
        row = data[0] if data else {}
        contacts = (row.get("ContactPerson") or {}).get("data") or []
        contact_ref = contacts[0].get("Ref") if contacts else False
        if not row.get("Ref") or not contact_ref:
            raise UserError(_("Nova Poshta did not create the recipient."))
        return row["Ref"], contact_ref, {}

    def _np_create_org_recipient(self, src):
        """An organization: Counterparty.save Organization with the code, then ContactPerson.save for the
        name and phone typed (Nova Poshta API docs).

        The answer must hold the same code: NP may create a counterparty without it (30000901811,
        "Контрагент створений без ЄДРПОУ"), such a recipient is never used."""
        src._np_check_recipient_code()
        code = np_utils.normalize_edrpou(src.np_recipient_edrpou)
        client = self.env["np.api.client"]
        not_found = _("Nova Poshta did not find an organization with the code %s. Check the code or make "
                      "the waybill for a private person.", code)
        try:
            data = client.call(self, "Counterparty", "save", {
                "CounterpartyType": const.RECIPIENT_ORG,
                "EDRPOU": code,
                "CounterpartyProperty": "Recipient",
            })
        except NpApiError as e:
            if set(e.error_codes) & set(const.ORG_INACTIVE_CODES):
                raise UserError(_("The EDRPOU of the recipient has the status 'terminated'.")) from e
            if set(e.error_codes) & set(const.ORG_NOT_FOUND_CODES):
                raise UserError(not_found) from e
            raise
        row = data[0] if data and isinstance(data[0], dict) else {}
        if not row.get("Ref"):
            raise UserError(_("Nova Poshta did not create the recipient."))
        if np_utils.edrpou_digits(row.get("EDRPOU")) != code:
            _logger.warning("NP: Counterparty.save Organization returned Ref %s without the code %s: not used",
                            row["Ref"], code)
            raise UserError(not_found)
        contacts = client.call(self, "ContactPerson", "save", {
            "CounterpartyRef": row["Ref"],
            "FirstName": src.np_recipient_first_name,
            "LastName": src.np_recipient_last_name,
            "MiddleName": src.np_recipient_middle_name or "",
            "Phone": np_utils.phone_for_api(src.np_recipient_phone),
        })
        contact = contacts[0] if contacts and isinstance(contacts[0], dict) else {}
        if not contact.get("Ref"):
            raise UserError(_("Nova Poshta did not create the contact person of the organization."))
        # The page names Description "the description of the counterparty" and FirstName "the name of the
        # organization"; which one holds "ТОВ «Ромашка»" is not checked (NOTES).
        name = (row.get("Description") or row.get("FirstName") or "").strip()
        return row["Ref"], contact["Ref"], {"name": name,
                                            "ownership": (row.get("OwnershipFormDescription") or "").strip()}

    @api.model
    def _np_address_data(self, src):
        """The address typed in `src` (np.shipment.mixin): street Ref and name, house, apartment,
        comment, spaces cleaned. With the recipient and the Ref of Address.save it is stored in
        stock.picking.np_doc_address: what the waybill holds, known without asking NP."""
        def clean(value):
            return re.sub(r"\s+", " ", value or "").strip()
        return {"street_ref": src.np_street_id.ref or "", "street": src.np_street_id.display_name or "",
                "house": clean(src.np_house), "flat": clean(src.np_flat), "note": clean(src.np_address_note)}

    @api.model
    def _np_same_address(self, new, stored):
        """True when the typed address (_np_address_data) is the one stored for the waybill (street Ref,
        house, apartment, comment; case does not matter). An old address without a street Ref never is."""
        if not (new and stored and new.get("street_ref") and stored.get("street_ref")):
            return False
        return all((new.get(k) or "").casefold() == (stored.get(k) or "").casefold()
                   for k in ("street_ref", "house", "flat", "note"))

    def _np_create_address(self, src, recipient_ref):
        """Address.save for the recipient counterparty (Nova Poshta API docs) -> the address data
        (_np_address_data) with `recipient` and `ref` (the Ref of the address, for RecipientAddress).

        A waybill keeps its address: NP allows changing or deleting an address only before a waybill
        uses it, so a changed address or a new recipient always gets a new one."""
        data = self._np_address_data(src)
        if not data["street_ref"]:
            raise UserError(_("Choose the street of the recipient's address from the Nova Poshta directory."))
        props = {"CounterpartyRef": recipient_ref, "StreetRef": data["street_ref"],
                 "BuildingNumber": data["house"]}
        if data["flat"]:
            props["Flat"] = data["flat"]
        if data["note"]:
            props["Note"] = data["note"][:const.ADDRESS_NOTE_MAX_LEN]
        rows = self.env["np.api.client"].call(self, "Address", "save", props)
        row = rows[0] if rows and isinstance(rows[0], dict) else {}
        if not row.get("Ref"):
            raise UserError(_("Nova Poshta did not create the recipient's address."))
        return dict(data, recipient=recipient_ref, ref=row["Ref"])

    def _np_goods_description(self, order, source=None):
        """Description of the shipment by default: the goods of the places (product field "NP
        description", else its name), no repeats, in the order of the places, cut to the limit.

        `source` holds the places (np.shipment.mixin), by default the order; the window passes itself.
        All of its places with their goods: those goods. One place, other cargo types or a place added
        by hand (its goods unknown): all the goods of the order (sale.order._np_pack_lines, no services).
        Documents, Pallets, Tires and wheels: the name of the type, always in Ukrainian (as in the account of
        Nova Poshta; const.CARGO_TYPES_NAMED)."""
        src = source if source is not None else order
        named = const.CARGO_TYPES_NAMED.get(src._np_cargo_code() or self.np_cargo_type)
        if named:
            return named
        contents = src._np_description_contents()
        if contents is None:
            contents = [{line.product_id: line.product_qty for line in order._np_pack_lines()}]
        products = [product for seat in contents for product in seat]
        # documents that go with other goods are not named (19.0.1.55.0); only documents: their names
        documents = [product for product in products if self._np_is_documents(product)]
        if documents and len(documents) < len(products):
            products = [product for product in products if product not in documents]
        names = [product.product_tmpl_id._np_description_name() for product in products]
        return np_utils.goods_description(names) or _("Goods")

    def _np_is_documents(self, product):
        """The product goes as 'Documents' (its type, its category, else the type of this delivery method)."""
        return (product.product_tmpl_id._np_cargo_type_source()[0] or self.np_cargo_type) == "Documents"

    def _np_order_number(self, order):
        """(value, problem) of the order number for the waybill; (False, False) when switched off."""
        self.ensure_one()
        if not self.np_send_order_number:
            return False, False
        return np_utils.order_number_for_np(order.name)

    @api.model
    def _np_send_date(self, record, date):
        """Send date of a new waybill: the date chosen in advance, but not in the past; empty or
        past -> today (in the time zone of the user, not UTC)."""
        today = fields.Date.context_today(record)
        return date if date and date > today else today

    def _np_document_props(self, picking, order, recipient_ref, contact_ref, source=None, address_ref=None):
        """methodProperties of InternetDocument.save (see emulator probes).

        `source` holds the Nova Poshta fields (np.shipment.mixin), by default the order; the
        "Update shipping cost" window passes itself to build InternetDocument.update.
        `address_ref`: Ref of the recipient's address (Address.save) for a delivery to an address;
        without it RecipientAddress is const.PENDING_ADDRESS (a request built only to compare).
        """
        src = source if source is not None else order
        vals = src._np_rate_values()
        props = self._np_price_props(order, vals)
        props.pop("RedeliveryCalculate", None)
        # Payers the order price was calculated with (empty on orders older than the fields)
        payer, backward = self._np_payers(vals)
        props.update({
            "Sender": self.np_sender_ref,
            "ContactSender": self.np_sender_contact_ref,
            "SendersPhone": np_utils.phone_for_api(self.np_sender_phone),
            "SenderAddress": (src._np_sender_point() or self.np_sender_warehouse_id).ref,
            "Recipient": recipient_ref,
            "ContactRecipient": contact_ref,
            "RecipientsPhone": np_utils.phone_for_api(src.np_recipient_phone),
            "PayerType": payer,
            "PaymentMethod": src.np_doc_payment_method or self.np_payment_method or "Cash",
            "DateTime": self._np_send_date(picking, src.np_doc_send_date).strftime("%d.%m.%Y"),
            "Description": (np_utils.clean_description(src.np_doc_description)
                            or self._np_goods_description(order)),
        })
        number, _problem = self._np_order_number(order)
        if number:
            props[const.ORDER_NUMBER_KEY] = number
        if src.np_delivery_kind == "address":
            # The Ref of Address.save, ServiceType WarehouseDoors (from _np_price_props):
            # Nova Poshta API docs. The emulator has no streets, so this
            # is checked only with mocks; the real API is not checked yet (emulator probes).
            props["RecipientAddress"] = address_ref or const.PENDING_ADDRESS
        else:
            props["RecipientAddress"] = src.np_warehouse_id.ref
        backward_data = []
        # Cash on delivery: in the first live waybill of the order only (another live waybill already has
        # it: partial shipment, same rule as the return of documents below; NOTES).
        if src.np_cod and not (order and order._np_cod_picking(exclude=picking)):
            amount = self._np_cod_amount_uah(order, src.np_cod_amount)
            # Nova Poshta API docs; the emulator accepts it,
            # the real API is not checked (NOTES).
            backward_data.append({
                "PayerType": backward, "CargoType": "Money", "RedeliveryString": "%d" % amount,
            })
        # Return of documents (19.0.1.56.0): its own element next to Money, in the first waybill of the
        # order only (another live waybill of the order already has it: partial shipment, NOTES).
        if src.np_return_docs and not (order and order._np_return_docs_picking(exclude=picking)):
            description = np_utils.clean_description(
                src.np_return_docs_description, const.RETURN_DOCS_DESCRIPTION_MAX_LEN)
            if not description:
                raise UserError(_("Enter the description of the documents for the return delivery"))
            backward_data.append(np_utils.return_docs_item(src.np_return_docs_payer, description))
        if backward_data:
            props["BackwardDeliveryData"] = backward_data
        return props

    def novaposhta_get_tracking_link(self, picking):
        number = picking.np_ttn_number or picking.carrier_tracking_ref
        return const.TRACKING_URL.format(number=number) if number else None

    def novaposhta_cancel_shipment(self, pickings):
        """Delete the waybills in NP (InternetDocument.delete, one document per request).

        Called by stock.picking.cancel_shipment (the 'Cancel' button next to the waybill number),
        which then clears carrier_tracking_ref and posts a message. Cancelling again is a no-op.
        """
        self.ensure_one()
        client = self.env["np.api.client"]
        for picking in pickings:
            if picking.np_ttn_ref:
                picking._np_refresh_before_cancel(self)
                if picking.np_state not in const.NP_CANCELLABLE_STATES:
                    raise UserError(_(
                        "The waybill %(number)s is already accepted for shipping (status: %(status)s), "
                        "it cannot be cancelled.",
                        number=picking.np_ttn_number,
                        status=picking.np_status_text or dict(
                            picking._fields["np_state"]._description_selection(self.env))[picking.np_state]))
                if picking.np_state == "cancelled":
                    # NP deleted the waybill itself (status 2), e.g. a waybill from a parcel locker not handed
                    # in within 6 hours: nothing to delete, only the number is removed here.
                    picking.message_post(body=_(
                        "Nova Poshta has already deleted waybill %s: it is removed here without a delete request.",
                        picking.np_ttn_number))
                else:
                    try:
                        data = client.call(self, "InternetDocument", "delete", {"DocumentRefs": picking.np_ttn_ref})
                    except UserError as e:
                        if picking._np_label_printed():
                            raise UserError(_(
                                "Nova Poshta did not delete waybill %(number)s: its label is already printed, "
                                "and after printing NP does not allow changing the waybill. "
                                "Cancel the shipment in the Nova Poshta account.\n\n%(error)s",
                                number=picking.np_ttn_number, error=e.args[0])) from e
                        raise
                    if not data:
                        raise UserError(_("Nova Poshta did not confirm the deletion of waybill %s.",
                                          picking.np_ttn_number))
            dropped = picking.np_scheduled_delivery
            picking.write({
                "np_estimated_date": False,
                "np_scheduled_delivery": False,
                "np_ttn_number": False,
                "np_ttn_ref": False,
                "np_doc_payload": False,
                "np_doc_address": False,
                "np_edit_blocked": False,
                "np_state": "cancelled" if picking.np_state else False,
                "np_status_final": True,
                "np_cod_state": "none",
                "np_status_date": fields.Datetime.now(),
            })
            picking._np_sync_order_date(dropped=dropped)

    # ---- Editing a waybill (InternetDocument.update) ----
    def _np_update_props(self, picking, window, recipient=None, address=None):
        """The update request (without Ref): the stored request of the waybill with the values of
        the "Update shipping cost" window on top (const.UPDATE_WINDOW_KEYS, built by the same
        code as InternetDocument.save), plus description, payment form and send date.

        `recipient`: (Recipient, ContactRecipient) of a recipient created for a new name.
        `address`: the address created for the window (_np_create_address). Without it, a delivery to an
        address keeps the Ref stored for the waybill when the address and the recipient are the same;
        else RecipientAddress is const.PENDING_ADDRESS: the caller makes the address and builds again.
        Raises UserError for values NP would refuse. The stored request is never modified.
        """
        self.ensure_one()
        old = picking._np_payload_dict()
        built = self._np_document_props(
            picking, picking.sale_id, old.get("Recipient"), old.get("ContactRecipient"), source=window,
            address_ref=address and address["ref"])
        props = json.loads(json.dumps(old))
        for key in const.UPDATE_WINDOW_KEYS:
            if key in built:
                props[key] = built[key]
            else:
                props.pop(key, None)
        if not window.np_sender_warehouse_id:
            # no point chosen in the window (e.g. the point of the waybill is not in the directory any
            # more): the waybill keeps its own point, never the point of the delivery method by accident
            for key in ("CitySender", "SenderAddress"):
                if old.get(key):
                    props[key] = old[key]
        if not self.np_send_order_number:
            props.pop(const.ORDER_NUMBER_KEY, None)   # the switch also stops it in update
        description = np_utils.clean_description(window.np_doc_description)
        if not description:
            raise UserError(_("Fill in the description of the shipment."))
        props["Description"] = description
        if window.np_doc_payment_method:
            props["PaymentMethod"] = window.np_doc_payment_method
        if window.np_doc_send_date:
            props["DateTime"] = window.np_doc_send_date.strftime("%d.%m.%Y")
        if recipient:
            props["Recipient"], props["ContactRecipient"] = recipient
        if props.get("RecipientAddress") == const.PENDING_ADDRESS:
            stored = picking._np_doc_address_dict()
            if (stored.get("ref") and stored.get("recipient") == props.get("Recipient")
                    and self._np_same_address(self._np_address_data(window), stored)):
                props["RecipientAddress"] = stored["ref"]   # the address of the waybill, not changed
        if props.get("PayerType") == "ThirdPerson":
            if old.get("PayerType") != "ThirdPerson":
                # the request needs the Ref of the third person, Odoo does not know it
                raise UserError(_("The third person cannot be set as the payer of a created waybill. "
                                  "Choose the sender or the recipient."))
            props["PaymentMethod"] = "NonCash"   # NP: a third person pays by bank transfer only
        self._np_check_declared_vs_cod(props)
        return props

    @api.model
    def _np_check_declared_vs_cod(self, props):
        """NP needs a declared value of at least the cash on delivery amount (save and update)."""
        cod = np_utils.cod_amount(props)
        if cod and np_utils.parse_cost(props.get("Cost")) < np_utils.parse_cost(cod):
            raise UserError(_(
                "The declared value (%(cost)s UAH) is less than the cash on delivery amount (%(cod)s UAH). "
                "Nova Poshta needs a declared value of at least the cash on delivery amount.",
                cost=props.get("Cost"), cod=cod))

    def _np_same_request(self, props, old):
        """Same request, ignoring the order number: switching it off alone is not a change."""
        skip = (const.ORDER_NUMBER_KEY,)
        return ({k: v for k, v in props.items() if k not in skip}
                == {k: v for k, v in old.items() if k not in skip})

    def _np_update_one(self, picking, props, names=None, address=None):
        """Send InternetDocument.update for one waybill; returns the check (see _np_verify_update)
        plus "after_timeout".

        Odoo data changes only after NP accepted the request (or, after a timeout, a check
        request shows that NP applied it). A refusal raises UserError, an answer that tells
        nothing raises NpUpdateUnclear; Odoo stays as it was in both cases.
        `names`: (recipient before, recipient after) for the chatter, when the name changed.
        `address`: the new address of the request (_np_create_address), stored with it.
        """
        self.ensure_one()
        if props.get("RecipientAddress") == const.PENDING_ADDRESS:
            raise UserError(_("The new address of the recipient was not created in Nova Poshta."))
        silent, hints = picking._np_edit_problems()
        if silent or hints:
            raise UserError("\n".join(silent + hints))
        old = picking._np_payload_dict()
        if self._np_same_request(props, old):
            raise UserError(_("Nothing was changed."))
        request = dict(props, Ref=picking.np_ttn_ref)
        try:
            data = self.env["np.api.client"].call(self, "InternetDocument", "update", request)
        except NpNetworkError as e:
            return self._np_update_unsure(picking, old, props, e.args[0], names, address)
        except UserError as e:
            raise self._np_update_refusal(picking, e) from e
        if not data:
            return self._np_update_unsure(
                picking, old, props, _("Nova Poshta confirmed the request without data."), names, address)
        return self._np_finish_update(picking, old, props, data[0], after_timeout=False, names=names,
                                      address=address)

    def _np_update_unsure(self, picking, old, props, reason, names=None, address=None):
        """No clear answer to the update: ask NP what the waybill holds now (getStatusDocuments).

        Applied -> store it (a clear success). Not applied -> UserError. Unknown -> NpUpdateUnclear.
        """
        number = picking.np_ttn_number
        unknown = _(
            "Nova Poshta gave no clear answer to the change of waybill %(number)s (%(reason)s) and the "
            "check could not tell whether the change was applied. The waybill in Nova Poshta may differ "
            "from Odoo: open it in the Nova Poshta account and compare. The data in Odoo is unchanged.",
            number=number, reason=reason)
        try:
            rows = picking.sudo()._np_fetch_status_rows(self, linked=False)
        except UserError as e:
            _logger.warning("NP update of %s: no check after '%s': %s", number, reason, e.args[0])
            raise NpUpdateUnclear(unknown) from e
        row = picking.sudo()._np_pick_status_row(rows)
        if row is None:
            raise NpUpdateUnclear(unknown)
        new_diff, old_diff = np_utils.waybill_row_diff(row, props), np_utils.waybill_row_diff(row, old)
        # only the fields the change really touched tell anything
        touched = [k for k in new_diff if k in old_diff
                   and str(new_diff[k]["expected"]) != str(old_diff[k]["expected"])]
        # a field that matches both requests (the billable DocumentWeight may be bigger than both weights)
        # tells nothing; a field that matches neither makes the answer unclear
        decisive = [k for k in touched if new_diff[k]["ok"] != old_diff[k]["ok"]]
        if any(not new_diff[k]["ok"] and not old_diff[k]["ok"] for k in touched):
            decisive = []
        if decisive and all(new_diff[k]["ok"] for k in decisive):
            _logger.warning("NP update of %s: no answer (%s), but the check shows it was applied", number, reason)
            return self._np_finish_update(
                picking, old, props, {"CostOnSite": row.get("DocumentCost")}, after_timeout=True, names=names,
                address=address)
        if decisive and all(old_diff[k]["ok"] for k in decisive):
            raise UserError(_(
                "Nova Poshta did not answer in time and the check shows that waybill %(number)s was NOT "
                "changed. The data in Odoo is unchanged. Try again later.", number=number))
        raise NpUpdateUnclear(unknown)

    def _np_code_text(self, code):
        """The clear text of an errorCode of update (const.UPDATE_ERROR_CODES) in the user's language, or ""."""
        lazy = const.UPDATE_ERROR_CODES.get(code)
        return str(lazy) if lazy else ""   # the lazy translation takes the language of self.env here

    def _np_update_refusal(self, picking, error):
        """The error to show for a refused InternetDocument.update: a clear text for a known code
        (const.UPDATE_ERROR_CODES, Nova Poshta API docs), then the answer of NP as
        it is with its codes. A label printed in the Nova Poshta account (code or text "already printed")
        and the other codes of const.UPDATE_BLOCKING_CODES give NpDocumentPrinted."""
        codes = tuple(getattr(error, "error_codes", ()) or ())
        np_text = getattr(error, "np_text", "") or str(error.args[0])
        printed = "already printed" in np_text.lower()
        known = []
        for code in codes + (("20000200154",) if printed else ()):
            text = self._np_code_text(code)
            if text and text not in known:
                known.append(text)
        message = _("Nova Poshta did not change waybill %(number)s: %(reason)s",
                    number=picking.np_ttn_number,
                    reason=" ".join(known) if known else _("Nova Poshta refused the change."))
        if codes:
            message += "\n" + _("Nova Poshta answer: %(text)s (codes %(codes)s)",
                                text=np_text, codes=", ".join(codes))
        else:
            message += "\n" + _("Nova Poshta answer: %s", np_text)
        message += "\n\n" + _("The waybill in Nova Poshta and the data in Odoo are unchanged.")
        blocking = printed or bool(set(codes) & set(const.UPDATE_BLOCKING_CODES))
        return (NpDocumentPrinted if blocking else NpUpdateRefused)(message)

    def _np_finish_update(self, picking, old, props, row, after_timeout, names=None, address=None):
        """Store the accepted change, verify it against NP, write the chatter note.

        The sales order is written by the caller (the "Update shipping cost" window)."""
        picking = picking.sudo()
        number = picking.np_ttn_number
        cost_before = picking.np_cost_on_site
        texts = {}
        stored = picking._np_doc_address_dict()
        if stored.get("ref"):
            texts[stored["ref"]] = picking._np_address_text(stored)
        vals = {"np_doc_payload": json.dumps(props, ensure_ascii=False, sort_keys=True)}
        if address:
            vals["np_doc_address"] = json.dumps(address, ensure_ascii=False, sort_keys=True)
            texts[address["ref"]] = picking._np_address_text(address)
        elif picking._np_waybill_kind(props)[0] != "address":
            vals["np_doc_address"] = False   # to a branch now
        cost = np_utils.parse_cost(row.get("CostOnSite"))
        if cost:
            vals["np_cost_on_site"] = cost
        estimated = np_utils.parse_np_date(row.get("EstimatedDeliveryDate"))
        if estimated and estimated != picking.np_estimated_date:
            # the new day; its time comes from the check request below or a later status update
            vals.update(np_estimated_date=estimated, np_scheduled_delivery=False)
        returned_number = str(row.get("IntDocNumber") or "").strip()
        if returned_number and returned_number != number:
            _logger.warning("NP update of %s returned another number %s", number, returned_number)
        picking.write(vals)   # first: the check request below uses the new recipient phone
        picking.np_cod_state = picking._np_cod_state_now()   # cash on delivery may be switched on/off
        check = self._np_verify_update(picking, props, old)
        picking._np_sync_order_date()
        picking.message_post(body=self.with_context(np_address_texts=texts)._np_update_note(
            picking, old, props, cost_before, picking.np_cost_on_site, after_timeout, check, names))
        return dict(check, after_timeout=after_timeout)

    def _np_verify_update(self, picking, props, old=None):
        """Read the waybill back (getStatusDocuments): {"warnings", "unchecked", "cod_problem"}.

        warnings: fields where NP returned a non-empty value different from what we sent; a missing
        or empty field is "could not verify", not a mismatch. unchecked: no field could be compared
        (neutral chatter line). cod_problem: when the waybill has or had cash on delivery, NP must
        show it as sent (Redelivery / RedeliverySum); a mismatch OR a missing answer is a problem,
        never silence. (The emulator does not return these fields: there it is always a problem.)
        """
        number = picking.np_ttn_number
        cod_wanted = bool(np_utils.cod_amount(props) or np_utils.cod_amount(old or {}))
        result = {"warnings": [], "unchecked": False, "cod_problem": False}
        try:
            rows = picking._np_fetch_status_rows(self, linked=False)
        except UserError as e:
            _logger.info("NP update of %s: verification request failed: %s", number, e.args[0])
            result["warnings"] = [_("Nova Poshta could not be asked to verify the change (%s).", e.args[0])]
            row = None
        else:
            row = picking._np_pick_status_row(rows)
            if row is not None:
                picking._np_store_delivery_date(row)
            diff = np_utils.waybill_row_diff(row, props) if row is not None else {}
            for name, item in diff.items():
                if cod_wanted and name in ("Redelivery", "RedeliverySum"):
                    continue   # checked below, more strictly
                if not item["ok"]:
                    result["warnings"].append(_("%(field)s: sent %(sent)s, Nova Poshta shows %(shown)s",
                                                field=name, sent=item["expected"], shown=item["actual"]))
            result["unchecked"] = not diff
        if result["warnings"]:
            _logger.warning("NP update of %s: Nova Poshta shows other data than sent: %s",
                            number, "; ".join(result["warnings"]))
        if cod_wanted and not np_utils.cod_row_matches(row, props):
            amount = np_utils.cod_amount(props)
            row = row or {}
            if any(str(row.get(k) or "").strip() for k in ("Redelivery", "RedeliverySum")):
                shown = _("Redelivery %(flag)s, sum %(sum)s",
                          flag=row.get("Redelivery") or "—", sum=row.get("RedeliverySum") or "—")
            else:
                shown = _("nothing")
            result["cod_problem"] = _(
                "Cash on delivery in the waybill does not match, check it in the Nova Poshta account. "
                "Sent: %(sent)s; Nova Poshta shows: %(shown)s.",
                sent=_("%s UAH", amount) if amount else _("no cash on delivery"), shown=shown)
            _logger.warning("NP update of %s: cash on delivery not confirmed: %s", number, result["cod_problem"])
        return result

    def _np_change_lines(self, picking, old, props, env_t, names=None):
        """'Label: before → after' for each field the update changes (texts of env_t's language).

        `names`: (recipient before, recipient after); the request holds only the NP Refs."""
        picking = picking.with_env(env_t)

        def value(key):
            return lambda p: self._np_change_value(env_t, key, p.get(key))

        def city(p):
            return picking._np_directory_record("np.city", p.get("CityRecipient")).display_name or p.get("CityRecipient")

        def place(p):
            return picking.with_context(np_address_texts=self.env.context.get("np_address_texts"))._np_place_text(p)

        def seat(p):
            return picking._np_seats_text(p.get("OptionsSeat") or [{}], with_weight=True)

        def tires(p):
            return picking._np_cargo_details_text(p.get("CargoDetails")) if p.get("CargoDetails") else ""

        def sender(p):
            point = self._np_sender_point(p)
            return point.display_name or p.get("SenderAddress") or ""

        def docs(p):
            return picking._np_return_docs_text(np_utils.backward_item(p, "Documents"))

        def cod(p):
            amount = np_utils.cod_amount(p)
            if not amount:
                return env_t._("No")
            payer = (np_utils.backward_item(p, "Money") or {}).get("PayerType")
            return env_t._("%(amount)s UAH, fee paid by %(payer)s", amount=picking._np_num(amount, 0),
                           payer=picking._np_label("np_backward_payer_type", payer) or "—")

        rows = [
            (env_t._("From"), sender),
            (env_t._("Delivery type"), lambda p: picking._np_label("np_delivery_kind", picking._np_waybill_kind(p)[0])),
            (env_t._("City"), city),
            (env_t._("Branch / address"), place),
            (env_t._("Recipient phone"), value("RecipientsPhone")),
            (env_t._("Cargo type"), lambda p: picking._np_label("np_cargo_type", p.get("CargoType"))),
            (env_t._("Tires and wheels"), tires),
            (env_t._("Weight, kg"), value("Weight")),
            (env_t._("Declared value"), value("Cost")),
            (env_t._("Box / volume"), seat),
            (env_t._("Description"), value("Description")),
            (env_t._("Delivery payer"), value("PayerType")),
            (env_t._("Payment form"), value("PaymentMethod")),
            (env_t._("Send date"), value("DateTime")),
            (env_t._("Cash on delivery"), cod),
            (env_t._("Return delivery of documents"), docs),
        ]
        lines = []
        if names and names[0] != names[1]:
            lines.append("%s: %s → %s" % (env_t._("Recipient"), names[0] or "—", names[1] or "—"))
        for label, get in rows:
            before, after = get(old) or "—", get(props) or "—"
            if before != after:
                lines.append("%s: %s → %s" % (label, before, after))
        return lines

    def _np_change_value(self, env_t, key, value):
        """A request value as the user reads it: numbers in the locale, labels instead of codes."""
        if value in (None, False, ""):
            return "—"
        if key == "Weight":
            return np_utils.format_number(env_t, value, 3)
        if key == "Cost":
            return np_utils.format_number(env_t, value, 0)
        if key == "RecipientsPhone":
            return np_utils.normalize_phone(value) or value
        fields_of = {"PayerType": ("sale.order", "np_payer_type"),
                     "PaymentMethod": ("delivery.carrier", "np_payment_method")}
        if key in fields_of:
            model, name = fields_of[key]
            return dict(env_t[model]._fields[name]._description_selection(env_t)).get(value, value)
        return value

    def _np_update_note(self, picking, old, props, cost_before, cost_after, after_timeout, check, names=None):
        """Chatter text: what changed, the NP price, verification warnings (language of the user)."""
        env_t = picking.with_context(lang=picking._np_message_lang()).env
        lines = self._np_change_lines(picking, old, props, env_t, names)
        note = env_t._("Waybill %(number)s changed in Nova Poshta.", number=picking.np_ttn_number)
        if after_timeout:
            note += " " + env_t._("Nova Poshta did not answer in time, the check request shows the change was applied.")
        body = "<p>%s</p><ul>%s</ul>" % (
            escape(note), "".join("<li>%s</li>" % escape(line) for line in lines))
        body += "<p>%s</p>" % escape(env_t._("NP price: %(before).2f → %(after).2f",
                                       before=cost_before, after=cost_after))
        if picking._np_label_printed():
            body += "<p>%s</p>" % escape(env_t._("The label printed earlier shows the old data."))
        if check["cod_problem"]:
            body += "<p class='text-danger'><b>%s</b></p>" % escape(check["cod_problem"])
        if check["warnings"]:
            body += "<p><b>%s</b></p><ul>%s</ul>" % (
                escape(env_t._("Nova Poshta shows other data than was sent, check the waybill in the NP account:")),
                "".join("<li>%s</li>" % escape(w) for w in check["warnings"]))
        if check["unchecked"]:
            body += "<p>%s</p>" % escape(env_t._(
                "Nova Poshta returned no data to compare, check the waybill in the Nova Poshta account."))
        return Markup(body)
