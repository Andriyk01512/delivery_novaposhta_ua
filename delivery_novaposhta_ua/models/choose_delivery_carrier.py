import logging
import math
from datetime import timedelta

from odoo import Command, api, fields, models, _
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tools.misc import format_date, formatLang

from . import np_constants as const
from . import np_utils
from .delivery_carrier import NpDocumentPrinted, NpUpdateRefused, NpUpdateUnclear
from .sale_order import NP_ORDER_FIELDS

# Fields loaded together from the order (weights and volume have their own computes).
NP_MAIN_FIELDS = tuple(f for f in NP_ORDER_FIELDS if f not in (
    "np_length_cm", "np_width_cm", "np_height_cm",
    "np_goods_weight", "np_box_weight", "np_total_weight", "np_volume"))
# Fields of the waybill that are not in the order (taken from the stored waybill data).
NP_DOC_FIELDS = ("np_doc_description", "np_doc_payment_method", "np_doc_send_date", "np_doc_description_manual")
# Rows of the customer's list ('From saved') chosen in the window.
NP_SAVED_FIELDS = ("np_saved_address_id", "np_saved_contact_id")
# Result of the automatic packing, computed once when the window opens (with the main values).
NP_PACK_FIELDS = ("np_pack_status", "np_pack_message", "np_pack_package_id", "np_pack_seats_auto",
                  "np_seat_mode", "np_pack_resettable")

_logger = logging.getLogger(__name__)


class ChooseDeliveryCarrier(models.TransientModel):
    """Nova Poshta block of the standard "Add shipping method" window.

    The carrier only receives the sale order (rate_shipment(order)), so the
    values typed here are written to the order before a rate is asked and on "Add".
    """
    _name = "choose.delivery.carrier"
    _inherit = ["choose.delivery.carrier", "np.shipment.mixin"]

    np_delivery_kind = fields.Selection(compute="_compute_np_values", store=True, readonly=False)
    np_city_id = fields.Many2one(compute="_compute_np_values", store=True, readonly=False)
    np_warehouse_id = fields.Many2one(compute="_compute_np_values", store=True, readonly=False)
    np_street_id = fields.Many2one(compute="_compute_np_values", store=True, readonly=False)
    np_house = fields.Char(compute="_compute_np_values", store=True, readonly=False)
    np_flat = fields.Char(compute="_compute_np_values", store=True, readonly=False)
    np_address_note = fields.Char(compute="_compute_np_values", store=True, readonly=False)
    np_recipient_last_name = fields.Char(compute="_compute_np_values", store=True, readonly=False)
    np_recipient_first_name = fields.Char(compute="_compute_np_values", store=True, readonly=False)
    np_recipient_middle_name = fields.Char(compute="_compute_np_values", store=True, readonly=False)
    # size: the web client reads the limit of the input from it (the field of the order is unchanged).
    np_recipient_phone = fields.Char(compute="_compute_np_values",
                                     store=True, readonly=False)
    np_recipient_type = fields.Selection(compute="_compute_np_values", store=True, readonly=False)
    np_recipient_edrpou = fields.Char(compute="_compute_np_values", store=True, readonly=False)
    # What Nova Poshta gave for the organization of the order: shown only while the type and the code are
    # those of the order (a new code gets its name when the waybill is created).
    np_recipient_org_name = fields.Char(string="Company name", compute="_compute_np_org_info")
    np_recipient_ownership = fields.Char(string="Ownership form", compute="_compute_np_org_info")
    # Red text under the code while it is typed (format, check digit); no network.
    np_recipient_code_error = fields.Char(string="Code error", compute="_compute_np_recipient_hints")
    # Why the type is "Organization" (the customer card, a saved contact), or that the code is missing.
    np_recipient_type_hint = fields.Char(string="Recipient type hint", compute="_compute_np_recipient_hints")
    np_recipient_code_missing = fields.Char(string="Code missing hint", compute="_compute_np_recipient_hints")
    np_noncash_recipient_note = fields.Char(string="Non-cash by the recipient note",
                                            compute="_compute_np_recipient_hints")
    np_packaging_kind = fields.Selection(compute="_compute_np_values", store=True, readonly=False)
    np_package_type_id = fields.Many2one(compute="_compute_np_values", store=True, readonly=False)
    np_cod = fields.Boolean(compute="_compute_np_values", store=True, readonly=False)
    np_cod_amount = fields.Float(compute="_compute_np_values", store=True, readonly=False)
    np_payer_type = fields.Selection(compute="_compute_np_values", store=True, readonly=False)
    np_backward_payer_type = fields.Selection(compute="_compute_np_values", store=True, readonly=False)
    # Return of documents (19.0.1.56.0, mockups 48/49): off by default, description 'Documents', the recipient pays.
    np_return_docs = fields.Boolean(compute="_compute_np_values", store=True, readonly=False)
    np_return_docs_description = fields.Char(compute="_compute_np_values", store=True, readonly=False)
    np_return_docs_payer = fields.Selection(compute="_compute_np_values", store=True, readonly=False)
    # "9 / 100" under the description of the documents (as under the main description)
    np_return_docs_counter = fields.Char(string="Documents description length",
                                         compute="_compute_np_return_docs_texts")
    # "What goes to the waybill": 'Additionally: Return delivery of documents, payer — Recipient'
    np_return_docs_text = fields.Char(string="Additionally", compute="_compute_np_return_docs_texts")
    # the description is empty (red hint; 'Add' / 'Update' refuse it)
    np_return_docs_missing = fields.Boolean(string="Documents description missing",
                                            compute="_compute_np_return_docs_texts")
    # partial shipment: the return of documents already went with the first waybill of the order
    np_return_docs_note = fields.Char(string="Return of documents note", compute="_compute_np_return_docs_texts")
    # Last COD amount filled in automatically (an amount typed by hand is never replaced).
    # four items as in the Nova Poshta account
    np_cargo_type = fields.Selection(compute="_compute_np_values", store=True, readonly=False)
    np_declared_value = fields.Float(compute="_compute_np_values", store=True, readonly=False)
    # 'Tires and wheels': the kinds and quantities (CargoDetails); the order's rows, else one empty row
    np_cargo_detail_ids = fields.One2many("choose.delivery.carrier.np.cargo.detail", "wizard_id",
                                          string="Tires and wheels", compute="_compute_np_values", store=True,
                                          readonly=False)
    # 'From': the point where the parcel is handed in (the point of the waybill when the order has one)
    np_sender_warehouse_id = fields.Many2one(compute="_compute_np_values", store=True, readonly=False)
    np_sender_kind = fields.Selection(const.SENDER_KINDS, string="Send type", compute="_compute_np_sender_place",
                                      store=True, readonly=False)
    np_sender_city_id = fields.Many2one("np.city", string="Sender city", compute="_compute_np_sender_place",
                                        store=True, readonly=False)
    np_sender_saved_id = fields.Many2one("np.warehouse", string="From saved points",
                                         compute="_compute_np_sender_place", store=True, readonly=False)
    np_sender_saved_ids = fields.Many2many("np.warehouse", string="Saved sender points",
                                           compute="_compute_np_sender_saved")
    np_has_sender_points = fields.Boolean(string="Has several sender points", compute="_compute_np_sender_saved")
    # Documents: NP accepts only 0.1 / 0.5 / 1 kg. Not stored: it mirrors np_total_weight.
    np_documents_weight = fields.Selection(
        const.DOCUMENTS_WEIGHTS, string="Weight", compute="_compute_np_documents_weight", readonly=False)
    np_cargo_warning = fields.Text(string="Cargo warning", compute="_compute_np_cargo_warning")
    # Why the cargo type is what it is (by the goods of the order, mockup 44) and what to check (19.0.1.55.0).
    np_cargo_auto_note = fields.Text(string="Cargo type by the goods", compute="_compute_np_cargo_auto")
    np_cargo_auto_warning = fields.Text(string="Cargo type check", compute="_compute_np_cargo_auto")
    np_sender_note = fields.Text(string="Sender point note", compute="_compute_np_sender_note")
    np_from_postomat = fields.Boolean(string="Sent from a parcel locker", compute="_compute_np_sender_note")
    np_cod_amount_auto = fields.Float(string="Automatic COD amount", digits="Product Price")

    np_goods_weight = fields.Float(compute="_compute_np_goods_weight", store=True, readonly=False)
    np_box_weight = fields.Float(compute="_compute_np_box", store=True, readonly=False)
    np_length_cm = fields.Float(compute="_compute_np_box", store=True, readonly=False)
    np_width_cm = fields.Float(compute="_compute_np_box", store=True, readonly=False)
    np_height_cm = fields.Float(compute="_compute_np_box", store=True, readonly=False)
    np_volume = fields.Float(compute="_compute_np_volume", store=True, readonly=False)
    np_total_weight = fields.Float(compute="_compute_np_total_weight", store=True, readonly=False)

    # Price lines of the last rate (order currency); "client pays" is the standard display_price.
    np_cost_delivery = fields.Monetary(string="Delivery", currency_field="currency_id", readonly=True)
    np_cost_pack = fields.Monetary(string="Packaging cost", currency_field="currency_id", readonly=True)
    np_cost_cod = fields.Monetary(string="Cash on delivery fee", currency_field="currency_id", readonly=True)
    np_cost_markup = fields.Monetary(string="Markup", currency_field="currency_id", readonly=True)
    # Delivery + packaging in hryvnia of the last rate (the recipient pays it NP on receipt).
    np_cost_recipient_uah = fields.Float(string="Recipient pays NP, UAH", readonly=True)
    np_recipient_pays_note = fields.Char(string="Recipient pays note", compute="_compute_np_recipient_pays_note")
    np_currency_warning = fields.Char(string="Currency warning", compute="_compute_np_currency_warning")
    np_invoiced_warning = fields.Char(string="Invoiced delivery line", compute="_compute_np_invoiced_warning")
    np_cod_hint = fields.Char(string="Cash on delivery hint", compute="_compute_np_cod_hint")
    # partial shipment (19.0.1.59.0): the cash on delivery already went with the first waybill (yellow)
    np_cod_waybill_note = fields.Char(string="Cash on delivery of a partial shipment",
                                      compute="_compute_np_cod_waybill_note")
    np_weight_warning = fields.Text(string="Weight warning", compute="_compute_np_weight_warning")
    np_fit_warning = fields.Text(string="Fit warning", compute="_compute_np_fit_warning")
    np_declared_cod_warning = fields.Char(string="Declared value below cash on delivery",
                                          compute="_compute_np_declared_cod_warning")
    # The shown rate was not recalculated after a change (the request failed or could not be made):
    # set by the automatic recalculation, cleared by a successful rate.
    np_rate_stale = fields.Boolean(string="Rate is out of date")
    np_prod_environment = fields.Boolean(related="carrier_id.prod_environment")
    # "What goes to the waybill": the seat built by the same code as the rate and the waybill (_np_seat).
    np_no_own_boxes = fields.Boolean(string="No own boxes", compute="_compute_np_no_own_boxes")
    np_seat_weight = fields.Float(string="Weight, kg", compute="_compute_np_seat_preview", digits=(16, 3))
    np_seat_dims = fields.Char(string="Dimensions", compute="_compute_np_seat_preview")
    np_seat_count = fields.Integer(string="Seats", compute="_compute_np_seat_preview")
    np_volumetric_hint = fields.Char(string="Volumetric weight hint", compute="_compute_np_seat_preview")

    # The order already has a waybill (SPEC "Зміна ТТН"): the line at the top of the window.
    # update: 'Update' sends InternetDocument.update first; same: nothing differs, nothing is sent;
    # invalid: NP would refuse these values; locked: mode 'View only' (np_view_only), the gray reason.
    np_waybill_status = fields.Selection(
        [("update", "Will be updated"), ("same", "Same as the waybill"), ("invalid", "Cannot be sent"),
         ("locked", "Not changed")], string="Waybill of the order", compute="_compute_np_waybill_status")
    np_waybill_status_text = fields.Text(string="Waybill status", compute="_compute_np_waybill_status")
    # Mode 'View only' (19.0.1.52.0, mockup 37): the order has a waybill that cannot be changed. Every
    # field of the window is read only, 'Update' and 'Get rate' are hidden (see _get_view), only 'Close'.
    np_view_only = fields.Boolean(string="View only", compute="_compute_np_view_only")
    # Waybill fields that are not in the order: from the stored waybill data.
    np_doc_description = fields.Char(string="Description", size=const.DESCRIPTION_MAX_LEN,
                                     compute="_compute_np_doc_values", store=True, readonly=False)
    # Description typed by hand: the places do not change it any more ('Update automatically' does).
    np_doc_description_manual = fields.Boolean(compute="_compute_np_doc_values", store=True, readonly=False)
    # The description the program builds from the places now: a typed text equal to it is not "by hand".
    np_doc_description_auto = fields.Char(string="Automatic description", compute="_compute_np_doc_values",
                                          store=True, readonly=False)
    # "55 / 100" under the description: its length and the limit of Nova Poshta
    np_doc_description_counter = fields.Char(string="Description length",
                                             compute="_compute_np_doc_description_counter")
    np_doc_payment_method = fields.Selection(const.PAYMENT_METHODS, string="Payment form",
                                             compute="_compute_np_doc_values", store=True, readonly=False)
    np_doc_send_date = fields.Date(string="Send date", compute="_compute_np_doc_values",
                                   store=True, readonly=False)
    # Last refusal / unclear answer of Nova Poshta to 'Update' (the window is opened again with it).
    np_update_error = fields.Text(string="Nova Poshta did not change the waybill", readonly=True)
    # Recipient created by Counterparty.save for a new name: reused when 'Update' is pressed again
    # after a failure with the same name and phone (no second counterparty in NP).
    np_new_recipient_key = fields.Char(string="New recipient: name and phone", readonly=True)
    np_new_recipient_ref = fields.Char(string="New recipient Ref", readonly=True)
    np_new_contact_ref = fields.Char(string="New recipient contact Ref", readonly=True)
    # Name and ownership form Nova Poshta gave for that new recipient (an organization)
    np_new_org_name = fields.Char(string="New recipient: company name", readonly=True)
    np_new_org_ownership = fields.Char(string="New recipient: ownership form", readonly=True)
    # The address created by an earlier 'Update' of this window (Address.save), used again on the next try
    # while the recipient and the address are the same: a refused update does not leave a second address.
    np_new_address_key = fields.Char(string="New address: recipient and address", readonly=True)
    np_new_address_ref = fields.Char(string="New address Ref", readonly=True)

    # 'From saved': the customer's list (res.partner tab 'Nova Poshta') of the delivery address of
    # the order. Choosing a row fills the block; the fields stay editable.
    np_shipping_partner_id = fields.Many2one(related="order_id.partner_shipping_id", string="Delivery address")
    np_saved_address_id = fields.Many2one(
        "np.partner.address", string="Saved address", compute="_compute_np_values", store=True, readonly=False,
        domain="[('partner_id', '=', np_shipping_partner_id), ('prod_environment', '=', np_prod_environment)]")
    np_saved_contact_id = fields.Many2one(
        "np.partner.contact", string="Saved contact", compute="_compute_np_values", store=True, readonly=False,
        domain="[('partner_id', '=', np_shipping_partner_id)]")
    np_has_saved_addresses = fields.Boolean(string="Has saved addresses", compute="_compute_np_has_saved")
    np_has_saved_contacts = fields.Boolean(string="Has saved contacts", compute="_compute_np_has_saved")

    # Automatic packing: suggested when the window opens for an order without Nova Poshta data, and
    # again when the destination changes while the manager has not touched the box (see
    # _np_pack_untouched); a box, packaging or dimensions changed by hand are never recalculated.
    # readonly=False: values of a recalculation in the form are kept on save.
    np_pack_status = fields.Selection(const.PACK_STATUSES, string="Packing status",
                                      compute="_compute_np_values", store=True, readonly=False)
    np_pack_message = fields.Text(string="Packing message", compute="_compute_np_values", store=True,
                                  readonly=False)
    np_pack_package_id = fields.Many2one("stock.package.type", string="Suggested box",
                                         compute="_compute_np_values", store=True, readonly=False)
    np_pack_show = fields.Boolean(string="Show packing message", compute="_compute_np_pack_show")
    # Signature of the places the automatic packing put in the table (see _np_seat_signature): the table
    # is "untouched" while its rows are equal to it.
    np_pack_seats_auto = fields.Json(string="Suggested places", compute="_compute_np_values", store=True,
                                     readonly=False)

    # Places (cargo 'Parcel'): the table always shows them. One place: the fields above are the place
    # (as before) and row 1 of the table only mirrors them (_np_sync_single_row; an edit of the row goes
    # back to the fields in _onchange_np_seat_ids). Two rows or more (np_seat_mode): the rows are the
    # places. Loaded from the order (its saved places, with the changes of the manager) or from the
    # automatic packing when the window opens without data.
    np_seat_ids = fields.One2many("choose.delivery.carrier.np.seat", "wizard_id", string="Places",
                                  compute="_compute_np_values", store=True, readonly=False)
    np_seat_mode = fields.Boolean(string="Several places", compute="_compute_np_values", store=True,
                                  readonly=False)
    # The cargo type 'Documents' drops the box; this remembers that the box / places were as the
    # automatic packing left them (or that nothing was there yet), so 'Parcel' packs again.
    np_pack_resettable = fields.Boolean(string="Packing may be made again", compute="_compute_np_values",
                                        store=True, readonly=False)
    # The order has a waybill that 'Update' cannot change: the places are not changed in this window.
    # An editable waybill: the places are edited as before the waybill (InternetDocument.update sends them).
    np_seats_locked = fields.Boolean(string="Places are locked", compute="_compute_np_seats_locked")
    # The order has a waybill (editable or not): no automatic packing of the places.
    np_has_waybill = fields.Boolean(string="The order has a waybill", compute="_compute_np_seats_locked")
    np_seats_total = fields.Char(string="Total", compute="_compute_np_seat_preview")
    np_seat_list_text = fields.Text(string="Places in the waybill", compute="_compute_np_seat_preview")
    np_seat_warning = fields.Text(string="Places warning", compute="_compute_np_seat_warning")
    # 'Tires and wheels' in "What goes to the waybill": the kinds and quantities (CargoDetails), one per line
    np_cargo_details_text = fields.Text(string="Kinds", compute="_compute_np_cargo_details_text")

    # ---- the waybill of the order ----

    def _np_order_waybills(self):
        """Waybill transfers of the order when this window works with the order's Nova Poshta data."""
        self.ensure_one()
        order = self.order_id
        if not self._np_is_active() or self.carrier_id != order.carrier_id:
            return self.env["stock.picking"]
        return order._np_waybill_pickings()

    def _np_waybill_payload(self):
        """Stored request of the only waybill of the order, else None."""
        self.ensure_one()
        pickings = self._np_order_waybills()
        payload = pickings._np_payload_dict() if len(pickings) == 1 else {}
        return payload or None

    def _np_sender_payload(self):
        """Whose sender point counts in the window. A waybill that can be changed (19.0.1.53.0): the point
        chosen in the window, as for 'Add' (None); a waybill that cannot be changed (mode 'View only'):
        the point of its stored request; no waybill: the point of the window / the delivery method."""
        self.ensure_one()
        if self._np_editable_waybill():
            return None
        return self._np_waybill_payload()

    def _np_check_sender_change(self, picking):
        """A new sender point for a created waybill: the rules of a new waybill apply to it (the point
        accepts parcels, the mode; from a parcel locker: cargo type, 10 000 UAH, one place, 20 kg,
        dimensions). Raises UserError before anything is sent. The same point: nothing is checked here
        (as before, NP decides)."""
        self.ensure_one()
        old = picking._np_payload_dict().get("SenderAddress")
        point = self.np_sender_warehouse_id
        if not point or point.ref == old:
            return
        blockers = self._np_send_blockers()
        if blockers:
            raise UserError(_("The waybill cannot be sent from '%(point)s': %(problems)s",
                              point=point.display_name, problems=" ".join(blockers)))

    @api.model
    def _get_view(self, view_id=None, view_type="form", **options):
        """Mode 'View only' in one place for the whole form (the core part and ours): every field the user
        can type in gets readonly "np_view_only or (its own rule)", every button invisible the same way.
        A field that is read only in the model (the hints, the status lines) is never touched: a readonly
        attribute of the view wins over the model, so "np_view_only" alone would make it an input (a
        Char hint became a one-line input cut to its width, 19.0.1.53.0). Fields of the lists inside
        (places, tires) are not touched: the list field itself becomes read only. 'Discard' and 'Close'
        (special="cancel") are left to the XML."""
        arch, view = super()._get_view(view_id, view_type, **options)
        if view_type != "form":
            return arch, view
        for node in arch.iter("field", "button"):
            if any(parent.tag == "field" for parent in node.iterancestors()):
                continue   # a column of a list inside the form: its own record, no np_view_only there
            if node.tag == "field":
                if node.get("invisible") in ("1", "True") or node.get("name") == "np_view_only":
                    continue
                own = node.get("readonly")
                if own in ("1", "True"):
                    continue
                field = self._fields.get(node.get("name"))
                if not own and (field is None or field.readonly):
                    continue   # read only in the model: stays read only, shown as text
                node.set("readonly", "np_view_only or (%s)" % own if own else "np_view_only")
            elif node.get("special") != "cancel":
                own = node.get("invisible")
                node.set("invisible", "np_view_only or (%s)" % own if own else "np_view_only")
        return arch, view

    @api.depends("order_id")
    def _compute_np_view_only(self):
        for wiz in self:
            order = wiz.order_id
            wiz.np_view_only = bool(order and order.np_has_waybill and not order.np_can_edit_waybill)

    def _np_check_not_view_only(self):
        """The buttons are hidden in the mode 'View only'; a call anyway (an old window) changes nothing."""
        for wiz in self.filtered("np_view_only"):
            raise UserError(wiz.order_id.np_edit_waybill_hint or wiz.order_id._np_several_waybills_text())

    def _np_window_title(self):
        """Title of the window: 'Change waybill' when the order has a waybill, else as the core."""
        if self.order_id.np_has_waybill:
            return _("Change waybill")
        return (_("Update shipping cost") if self.env.context.get("carrier_recompute")
                else _("Add a shipping method"))

    def _np_editable_waybill(self):
        """The order's only waybill if it can be changed now, else empty."""
        self.ensure_one()
        pickings = self._np_order_waybills()
        return pickings if len(pickings) == 1 and self.order_id.np_can_edit_waybill else pickings.browse()

    @api.depends("order_id", "carrier_id")
    def _compute_np_doc_values(self):
        """Waybill block: the stored waybill data when the order has one waybill, else the order's
        values (by default: goods, the payment form of the delivery method, no date)."""
        for wiz in self:
            if not wiz._np_is_active():
                wiz.np_doc_description = wiz.np_doc_payment_method = wiz.np_doc_send_date = False
                wiz.np_doc_description_manual = wiz.np_doc_description_auto = False
                continue
            pickings = wiz._np_order_waybills()
            payload = pickings._np_payload_dict() if len(pickings) == 1 else {}
            order, carrier = wiz.order_id, wiz.carrier_id
            # the places of the window (computed with the main values) give the automatic text
            auto = carrier._np_goods_description(order, source=wiz)
            if payload:
                method = payload.get("PaymentMethod")
                description = payload.get("Description") or False
                wiz.np_doc_payment_method = method if method in dict(const.PAYMENT_METHODS) else False
                wiz.np_doc_send_date = np_utils.parse_np_date(payload.get("DateTime")) or False
            else:
                description = order.np_doc_description or False
                wiz.np_doc_payment_method = order.np_doc_payment_method or carrier.np_payment_method or "Cash"
                wiz.np_doc_send_date = order.np_doc_send_date or False
            manual = bool(description and order.np_doc_description_manual)
            wiz.np_doc_description = description or auto
            wiz.np_doc_description_manual = manual
            # not by hand: the shown text is the automatic one (the places change it from now on)
            wiz.np_doc_description_auto = auto if manual else wiz.np_doc_description

    @api.depends("np_doc_description")
    def _compute_np_doc_description_counter(self):
        for wiz in self:
            wiz.np_doc_description_counter = "%s / %s" % (len(wiz.np_doc_description or ""),
                                                          const.DESCRIPTION_MAX_LEN)

    def _np_refresh_description(self, force=False):
        """Build the description from the places again (sale.order rules, see
        delivery.carrier._np_goods_description). A description typed by hand stays, unless `force`
        ('Update automatically'). Nothing on a waybill that cannot be changed."""
        self.ensure_one()
        if not self._np_is_active() or self.np_seats_locked:
            return
        text = self.carrier_id._np_goods_description(self.order_id, source=self)
        vals = {"np_doc_description_auto": text}
        if force or not self.np_doc_description_manual:
            vals["np_doc_description_manual"] = False
            if (self.np_doc_description or "") != text:
                vals["np_doc_description"] = text
        self.update(vals)

    @api.onchange("np_doc_description")
    def _onchange_np_doc_description(self):
        """Typed by hand when it differs from the automatic text; emptied: built again at once."""
        if not self._np_is_active():
            return
        text = (self.np_doc_description or "").strip()
        if not text:
            self.np_doc_description_manual = False
            self._np_refresh_description(force=True)
        else:
            self.np_doc_description_manual = text != (self.np_doc_description_auto or "").strip()

    def action_np_refresh_description(self):
        """'Update automatically': the description of the places again, the text typed by hand is lost.
        Only the window changes (nothing to Nova Poshta, nothing to the order before the confirmation)."""
        self.ensure_one()
        self._np_refresh_description(force=True)
        return self._np_reopen()

    def _np_initial_send_date(self):
        """The send date the window was opened with: of the stored waybill, else of the order."""
        self.ensure_one()
        pickings = self._np_order_waybills()
        payload = pickings._np_payload_dict() if len(pickings) == 1 else {}
        if payload:
            return np_utils.parse_np_date(payload.get("DateTime")) or False
        return self.order_id.np_doc_send_date or False

    def _np_check_send_date(self):
        """Send date: not later than today + 6 days (always); not earlier than today when it was
        changed in the window (an old date of the waybill does not block other changes). 'Today' is
        in the time zone of the user."""
        self.ensure_one()
        date = self.np_doc_send_date
        if not self._np_is_active() or not date:
            return
        today = fields.Date.context_today(self)
        last = today + timedelta(days=const.SEND_DATE_MAX_DAYS)
        if date > last:
            raise UserError(_(
                "The send date cannot be later than %(date)s (%(days)s days from today): "
                "Nova Poshta does not accept a later date.",
                date=format_date(self.env, last), days=const.SEND_DATE_MAX_DAYS))
        if date < today and date != self._np_initial_send_date():
            raise UserError(_("The send date cannot be earlier than today."))

    def _np_check_phone(self):
        """Clear error for an empty or wrong recipient phone, and for the code of an organization
        (only for Nova Poshta)."""
        self.ensure_one()
        if self._np_is_active():
            self._np_check_recipient_phone()
            self._np_check_recipient_code()

    @api.depends("order_id", "carrier_id", *NP_ORDER_FIELDS, *NP_DOC_FIELDS, "np_seat_ids", "np_seat_ids.np_weight",
                 "np_seat_ids.np_package_type_id", "np_seat_ids.np_length_cm", "np_seat_ids.np_width_cm",
                 "np_seat_ids.np_height_cm")
    def _compute_np_waybill_status(self):
        """Status line of the order's waybill; nothing without a waybill (as before). No network."""
        for wiz in self:
            status, text = False, False
            pickings = wiz._np_order_waybills()
            if pickings and wiz._np_editable_waybill():
                status, text = wiz._np_update_status(pickings)
            elif pickings:
                # mode 'View only': the reason alone, as in the order and the transfer (mockups 37, 38)
                silent, hints = pickings._np_edit_problems() if len(pickings) == 1 else ([], [])
                status = "locked"
                text = wiz.order_id.np_edit_waybill_hint or (hints + silent + [""])[0] or False
            wiz.np_waybill_status = status
            wiz.np_waybill_status_text = text

    def _np_recipient_names(self):
        """(recipient in the order, recipient in this window): the request holds only the recipient's NP
        Ref, the order holds the recipient the waybill was made with. The text holds the type and the code
        of an organization (_np_recipient_label): a new code is a new recipient."""
        self.ensure_one()
        return self.order_id._np_recipient_label(), self._np_recipient_label()

    def _np_update_status(self, picking):
        """(status, text) of an editable waybill: what 'Update' would send."""
        number = picking.np_ttn_number
        try:
            self._np_check_send_date()
            self._np_check_sender_change(picking)
            props = self.carrier_id._np_update_props(picking, self)
        except UserError as e:
            return "invalid", _("Waybill %(number)s cannot be updated with these values: %(error)s",
                                number=number, error=e.args[0])
        names = self._np_recipient_names()
        old = picking._np_payload_dict()
        if self.carrier_id._np_same_request(props, old) and names[0] == names[1]:
            return "same", _("Waybill %s matches these values: nothing is sent to Nova Poshta.", number)
        texts = {const.PENDING_ADDRESS: picking._np_address_text(self.carrier_id._np_address_data(self))}
        lines = self.carrier_id.with_context(np_address_texts=texts)._np_change_lines(
            picking, old, props, self.env, names)
        text = _("Waybill %s will be updated in Nova Poshta.", number)
        if lines:
            text += "\n" + "\n".join(lines)
        return "update", text

    # ---- loading values ----

    def _np_is_active(self):
        self.ensure_one()
        return self.delivery_type == "novaposhta" and bool(self.order_id)

    def _np_reuse_order(self):
        """True when the order already holds Nova Poshta data to show again."""
        self.ensure_one()
        order = self.order_id
        return order.carrier_id == self.carrier_id and order._np_has_data()

    def _np_book(self):
        """(contacts, addresses) saved for the delivery address of the order, top row first.
        Addresses only of the mode of the delivery method (test / production): Refs differ."""
        self.ensure_one()
        partner = self.order_id.partner_shipping_id
        Contact, Address = self.env["np.partner.contact"], self.env["np.partner.address"]
        if not partner or not self._np_is_active():
            return Contact, Address
        return (Contact.search([("partner_id", "=", partner.id)]),
                Address.search([("partner_id", "=", partner.id),
                                ("prod_environment", "=", bool(self.carrier_id.prod_environment))]))

    def _np_window_contact(self):
        self.ensure_one()
        return {"last_name": self.np_recipient_last_name, "first_name": self.np_recipient_first_name,
                "middle_name": self.np_recipient_middle_name, "phone": self.np_recipient_phone,
                "recipient_type": self.np_recipient_type or const.RECIPIENT_PERSON,
                "edrpou": self.np_recipient_edrpou}

    def _np_partner_code(self):
        """(the customer of the delivery address is a company, the code in its 'Tax ID' or None). The
        card is only read: a code typed in the window never goes there."""
        self.ensure_one()
        partner = self.order_id.partner_shipping_id.commercial_partner_id
        if not partner.is_company:
            return False, None
        return True, np_utils.edrpou_digits(partner.vat)

    def _np_detected_recipient(self):
        """(type, code) for a window opened without Nova Poshta data: a company is an organization with
        the code of its 'Tax ID' (empty when there is none: the manager types it), else a private person."""
        company, code = self._np_partner_code()
        return (const.RECIPIENT_ORG, code or False) if company else (const.RECIPIENT_PERSON, False)

    @api.model
    def _np_default_contact(self, contacts, recipient_type, code):
        """The top saved contact of this type (an organization: of this code, or any code when the card
        has none), else empty. A company's list: its top row (all rows are its contact persons)."""
        if contacts and contacts[0]._np_org_book():
            return contacts[:1]
        for rec in contacts:
            if recipient_type == const.RECIPIENT_ORG:
                if rec.recipient_type == const.RECIPIENT_ORG and (not code or rec.edrpou == code):
                    return rec
            elif rec.recipient_type != const.RECIPIENT_ORG:
                return rec
        return contacts.browse()

    def _np_window_address(self):
        self.ensure_one()
        return {"kind": self.np_delivery_kind, "city_id": self.np_city_id,
                "warehouse_id": self.np_warehouse_id, "street_id": self.np_street_id,
                "house": self.np_house, "flat": self.np_flat, "note": self.np_address_note}

    @api.depends("order_id", "carrier_id")
    def _compute_np_has_saved(self):
        for wiz in self:
            contacts, addresses = wiz._np_book() if wiz.order_id else (False, False)
            wiz.np_has_saved_contacts = bool(contacts)
            wiz.np_has_saved_addresses = bool(addresses)

    @api.depends("order_id", "carrier_id")
    def _compute_np_values(self):
        empty = {name: False for name in NP_MAIN_FIELDS + NP_SAVED_FIELDS + NP_PACK_FIELDS}
        empty["np_seat_ids"] = [Command.clear()]
        empty["np_cargo_detail_ids"] = [Command.clear()]
        for wiz in self:
            if not wiz._np_is_active():
                wiz.update(empty)
                continue
            order, carrier = wiz.order_id, wiz.carrier_id
            if wiz._np_reuse_order():
                vals = {name: order[name] for name in NP_MAIN_FIELDS}
                vals["np_sender_warehouse_id"] = wiz._np_initial_sender_point(order.np_sender_warehouse_id)
                # saved places (with the changes of the manager) are shown as saved, never packed again
                vals.update(wiz._np_seat_rows_vals([seat._np_values() for seat in order.np_seat_ids]))
                vals.update(wiz._np_cargo_detail_rows_vals([row._np_values() for row in order.np_cargo_detail_ids]))
                # Orders saved before the payer fields existed
                vals["np_payer_type"] = vals["np_payer_type"] or carrier.np_payer_type
                # orders saved before 19.0.1.51.0: a private person
                vals["np_recipient_type"] = vals["np_recipient_type"] or const.RECIPIENT_PERSON
                vals["np_backward_payer_type"] = (
                    vals["np_backward_payer_type"] or carrier.np_backward_payer_type)
                vals["np_return_docs_payer"] = vals["np_return_docs_payer"] or "Recipient"
                if not vals["np_return_docs"]:
                    vals["np_return_docs_description"] = _("Documents")
                # Orders saved before these fields existed: the rule of the carrier
                vals["np_cargo_type"] = vals["np_cargo_type"] or carrier.np_cargo_type or "Parcel"
                vals["np_declared_value"] = (
                    vals["np_declared_value"] or wiz._np_default_declared_value())
                # documents, pallets, tires have no box: 'Parcel' may pack, nothing of the manager is lost
                vals["np_pack_resettable"] = vals["np_cargo_type"] != "Parcel"
                wiz.update(wiz._np_with_phone_prefix(vals))
                wiz._np_mark_saved_rows()
                wiz._np_sync_single_row()
                continue
            vals = dict(empty)
            vals.pop("np_seat_ids")   # set by the packing below (none for documents)
            vals.pop("np_cargo_detail_ids")
            vals.update(wiz._np_seat_rows_vals([]))
            vals.update({
                "np_delivery_kind": "warehouse",
                "np_packaging_kind": "own",
                "np_cod": carrier.np_cod_default,
                "np_cod_amount": wiz._np_order_goods_total(),
                "np_payer_type": carrier.np_payer_type,
                "np_backward_payer_type": carrier.np_backward_payer_type,
                "np_return_docs": False,
                "np_return_docs_description": _("Documents"),
                "np_return_docs_payer": "Recipient",
                "np_cargo_type": carrier.np_cargo_type or "Parcel",
                "np_declared_value": wiz._np_default_declared_value(),
                "np_sender_warehouse_id": wiz._np_initial_sender_point(),
            })
            # Address and recipient come only from the top rows of the customer's list; nothing saved:
            # empty (the partner's name and phone are never used).
            # The type and the code of the recipient: from the customer card (a company is an organization);
            # the recipient: the top saved contact of that type (and code).
            contacts, addresses = wiz._np_book()
            recipient_type, code = wiz._np_detected_recipient()
            contact = wiz._np_default_contact(contacts, recipient_type, code)
            vals.update(wiz._np_address_fill(addresses[:1]))
            vals.update(np_recipient_type=recipient_type, np_recipient_edrpou=code)
            vals.update(wiz._np_contact_fill(contact))
            vals.update(np_saved_address_id=addresses[:1], np_saved_contact_id=contact)
            # the cargo type by the goods of the order (19.0.1.55.0, mockup 44); the hints say why
            found = order._np_cargo_by_goods(carrier)
            if found:
                vals["np_cargo_type"] = found["cargo"]
            if vals["np_cargo_type"] == "Parcel":   # no box for documents, pallets, tires
                vals.update(wiz._np_pack_values(vals))
            else:
                vals["np_pack_resettable"] = True
            tires = (found and found["tires"]) or [wiz._np_new_cargo_detail()]
            vals.update(wiz._np_cargo_detail_rows_vals(tires if vals["np_cargo_type"] == "TiresWheels" else []))
            wiz.update(wiz._np_with_phone_prefix(vals))
            wiz._np_sync_single_row()

    @api.model
    def _np_with_phone_prefix(self, vals):
        """No phone from the order or the customer's list: the field starts with '+38' (the manager
        types the 10 digits). A phone that is there is never changed; the partner's phone is not used."""
        if np_utils.phone_is_empty(vals.get("np_recipient_phone")):
            vals = dict(vals, np_recipient_phone=np_utils.PHONE_PREFIX)
        return vals

    def _np_mark_saved_rows(self):
        """Window opened with the order's data: 'From saved' shows the rows equal to it, if any."""
        self.ensure_one()
        partner = self.order_id.partner_shipping_id
        if not partner:
            return
        contacts, addresses = self._np_book()
        found = partner._np_find_delivery(self._np_window_contact(), self._np_window_address())
        self.np_saved_contact_id = found["contact"] if found["contact"] in contacts else False
        self.np_saved_address_id = found["address"] if found["address"] in addresses else False

    @api.model
    def _np_address_fill(self, rec):
        """Window values of a saved address (empty record: nothing)."""
        if not rec:
            return {}
        vals = {"np_delivery_kind": rec.kind, "np_city_id": rec.city_id}
        if rec.kind == "address":
            vals.update(np_warehouse_id=False, np_street_id=rec.street_id, np_house=rec.house, np_flat=rec.flat,
                        np_address_note=rec.note)
        else:
            vals.update(np_warehouse_id=rec.warehouse_id, np_street_id=False, np_house=False,
                        np_flat=False, np_address_note=False)
        return vals

    @api.model
    def _np_contact_fill(self, rec):
        """Window values of a saved recipient (empty record: nothing)."""
        if not rec:
            return {}
        vals = {"np_recipient_last_name": rec.last_name, "np_recipient_first_name": rec.first_name,
                "np_recipient_middle_name": rec.middle_name, "np_recipient_phone": rec.phone}
        if rec._np_org_book():
            return vals   # a contact person of the company: the type and the code of the window stay
        org = rec.recipient_type == const.RECIPIENT_ORG
        vals.update(np_recipient_type=const.RECIPIENT_ORG if org else const.RECIPIENT_PERSON,
                    np_recipient_edrpou=rec.edrpou if org else False)
        return vals

    def _np_window_matches(self, rec):
        """True when the block of the window already holds this saved row (spaces, case, phone format
        do not matter): choosing it again must not rewrite what was typed or came from the order."""
        Partner = self.env["res.partner"]
        if rec._name == "np.partner.contact":
            # the list of the row: a company's rows compare only the name and the phone
            vals = rec.partner_id._np_contact_vals(self._np_window_contact())
        else:
            vals = Partner._np_address_vals(self._np_window_address())
        return bool(vals) and self.env[rec._name].new(dict(vals, partner_id=rec.partner_id.id))._np_key() == rec._np_key()

    @api.onchange("np_saved_address_id")
    def _onchange_np_saved_address_id(self):
        rec = self.np_saved_address_id
        if rec and not self._np_window_matches(rec):
            self.update(self._np_address_fill(rec))

    @api.onchange("np_saved_contact_id")
    def _onchange_np_saved_contact_id(self):
        rec = self.np_saved_contact_id
        if rec and not self._np_window_matches(rec):
            self.update(self._np_contact_fill(rec))

    def _np_default_declared_value(self):
        """Declared value by default: the order total when the carrier says so, else empty."""
        self.ensure_one()
        if self.carrier_id.np_declared_value_from_order:
            return self._np_order_goods_total()
        return 0.0

    def _compute_np_no_own_boxes(self):
        has_own = bool(self.env["stock.package.type"].search_count(
            [("package_carrier_type", "in", ("none", False))], limit=1))
        for wiz in self:
            wiz.np_no_own_boxes = not has_own

    @api.depends("np_cargo_type", "np_total_weight", "np_length_cm", "np_width_cm", "np_height_cm",
                 "np_volume", "np_packaging_kind", "np_package_type_id", "np_seat_ids",
                 "np_seat_ids.np_weight", "np_seat_ids.np_length_cm", "np_seat_ids.np_width_cm",
                 "np_seat_ids.np_height_cm", "np_seat_ids.np_package_type_id", "np_seat_ids.np_packaging_kind")
    def _compute_np_seat_preview(self):
        """The places as they go to Nova Poshta (same _np_seats as the rate and the waybill) and a hint
        about the volumetric weight. Information only: it changes neither the rate nor the waybill."""
        for wiz in self:
            wiz.np_seat_weight = 0.0
            wiz.np_seat_dims = False
            wiz.np_seat_count = 0
            wiz.np_volumetric_hint = False
            wiz.np_seats_total = False
            wiz.np_seat_list_text = False
            if not wiz._np_is_active():
                continue
            rows = wiz._np_multi_seat_rows()
            seated = (wiz.np_cargo_type or "Parcel") in const.CARGO_TYPES_SEATS
            if rows or seated:
                # the line under the table of places, one place too (its fields)
                # every place at least the NP minimum, as in the waybill (_np_seats)
                kg = ([max(wiz._np_weight_in_kg(row.np_weight), const.MIN_WEIGHT_KG) for row in rows] if rows
                      else [max(wiz._np_weight_in_kg(wiz.np_total_weight), const.MIN_WEIGHT_KG)])
                volume = sum(row.np_volume for row in rows) if rows else wiz.np_volume
                wiz.np_seats_total = _(
                    "Total places: %(count)s, weight %(weight)s kg, volume %(volume)s m³",
                    count=len(rows) or 1, weight=np_utils.format_number(self.env, sum(kg), 3, strip=True),
                    volume=np_utils.format_number(self.env, volume, 6, strip=True))
            if not (wiz.np_total_weight > 0 or rows):
                continue
            vals = wiz._np_rate_values()
            cargo = vals.get("cargo_type") or wiz.carrier_id.np_cargo_type or "Parcel"
            seats, weight = wiz.carrier_id._np_seats(vals, cargo)
            wiz.np_seat_weight = weight
            wiz.np_seat_count = len(seats)
            if cargo != "TiresWheels":
                # every place with its weight (3 decimals, as the weight of the waybill) and size
                lines = []
                for number, place in enumerate(seats, 1):
                    text = _("Place %(number)s: %(weight)s kg", number=number,
                             weight=np_utils.format_number(self.env, place["weight"], 3))
                    if "volumetricLength" in place:
                        text += ", " + _("%(l)s x %(w)s x %(h)s cm", l=place["volumetricLength"],
                                         w=place["volumetricWidth"], h=place["volumetricHeight"])
                    else:
                        text += ", " + _("dimensions not set")
                    lines.append(text)
                wiz.np_seat_list_text = "\n".join(lines)
            if len(seats) > 1:
                continue
            seat = seats[0]
            if "volumetricLength" in seat:
                wiz.np_seat_dims = _("%(l)s x %(w)s x %(h)s cm", l=seat["volumetricLength"],
                                     w=seat["volumetricWidth"], h=seat["volumetricHeight"])
            hint = np_utils.volumetric_weight_kg(seat)
            if hint and hint > wiz.np_seat_weight and cargo != "Documents":
                wiz.np_volumetric_hint = _(
                    "Nova Poshta takes the bigger of two: actual %(actual)s kg or volumetric %(vol)s kg "
                    "(length x width x height / 4000). Information only: the rate and the waybill "
                    "use the weight above.",
                    actual=np_utils.format_number(self.env, wiz.np_seat_weight, 2),
                    vol=np_utils.format_number(self.env, hint, 2))

    @api.depends("np_cargo_type", "np_cargo_detail_ids", "np_cargo_detail_ids.np_tires_wheels_id",
                 "np_cargo_detail_ids.np_amount")
    def _compute_np_cargo_details_text(self):
        for wiz in self:
            amounts = wiz._np_tires_amounts() if wiz.np_cargo_type == "TiresWheels" else {}
            wiz.np_cargo_details_text = "\n".join(
                "%s × %d" % (kind.display_name, amount) for kind, amount in amounts.items()) or False

    @api.model
    def _np_new_cargo_detail(self):
        """A new row of the table 'Tires and wheels': no kind yet, 1 piece."""
        return {"kind": self.env["np.tires.wheels"], "amount": 1}

    @api.model
    def _np_cargo_detail_rows_vals(self, details):
        """Window values for the rows 'Tires and wheels' [{"kind", "amount"}] (also built by the program)."""
        return {"np_cargo_detail_ids": self._np_cargo_detail_create_vals(details)}

    def _np_apply_tires_weight(self):
        """'Tires and wheels': the weight is the weight of the directory x quantity of the rows; without a
        complete row or with a kind of no weight (the emulator), the weight of the goods of the order."""
        self.ensure_one()
        weight_kg = self._np_tires_weight_kg()
        goods = (self._np_weight_from_kg(weight_kg) if weight_kg is not None
                 else self.order_id._np_goods_weight(self.carrier_id))
        self.update({"np_goods_weight": goods, "np_box_weight": 0.0})
        self.np_total_weight = goods

    @api.depends("order_id", "carrier_id", "np_cargo_type", "np_goods_weight", "np_cargo_detail_ids",
                 "np_cargo_detail_ids.np_tires_wheels_id", "np_cargo_detail_ids.np_amount")
    @api.depends_context("lang")
    def _compute_np_cargo_auto(self):
        for wiz in self:
            notes, warnings = wiz._np_cargo_auto_texts() if wiz._np_is_active() else ([], [])
            wiz.np_cargo_auto_note = "\n".join(notes) or False
            wiz.np_cargo_auto_warning = "\n".join(warnings) or False

    def _np_cargo_auto_texts(self):
        """([blue], [yellow]) texts about the cargo type by the goods of the order (sale.order._np_cargo_by_goods):
        where the type comes from, documents that go with another type, the weight step of documents,
        several types, kinds of tires not found, goods changed after the save. Never blocks anything."""
        self.ensure_one()
        order = self.order_id
        found = order._np_cargo_by_goods(self.carrier_id)
        if not found:
            return [], []
        labels = dict(self._fields["np_cargo_type"]._description_selection(self.env))
        cargo = self.np_cargo_type
        notes, warnings = [], []
        if found["mixed"]:
            warnings.append(_(
                "The order has different cargo types (%(types)s). The type of the delivery method is chosen: check "
                "it by hand. For two types make two waybills: after the first waybill is created, change the type "
                "in the waybill of the second transfer (button 'Change waybill').",
                types=", ".join(labels.get(code, code) for code in found["types"] if code != "Documents")))
            return notes, warnings
        goods_changed = (self._np_reuse_order() and order.np_cargo_goods_key
                         and order.np_cargo_goods_key != order._np_cargo_goods_key())
        by_goods = not (isinstance(found["source"], str) and found["source"] == "carrier")
        if goods_changed and by_goods and found["cargo"] != cargo:
            warnings.append(_(
                "The goods of the order changed after it was saved: by the goods the cargo type is '%(found)s', in "
                "the window '%(cargo)s'. The type is not changed: check it by hand.",
                found=labels.get(found["cargo"]), cargo=labels.get(cargo)))
        elif (goods_changed and cargo == "TiresWheels" and found["cargo"] == cargo
              and self._np_tires_amounts() != {row["kind"]: row["amount"] for row in found["tires"] if row["kind"]}):
            warnings.append(_(
                "The goods of the order changed after it was saved: the kinds and quantities of the table may not "
                "match the order any more. Check the table."))
        if cargo != found["cargo"]:
            return notes, warnings
        if cargo == "TiresWheels":
            notes.append(_("The type and the kinds are set by the goods of the order. The quantity is taken from "
                           "the order lines."))
        elif by_goods and not found["documents_absorbed"]:
            notes.append(self._np_cargo_source_text(found["source"]))
        if found["documents_absorbed"]:
            notes.append(_("Documents go with the tires and wheels: no separate type 'Documents' is needed. The "
                           "weight of tires and wheels is taken from the directory of Nova Poshta, the weight of "
                           "the documents is not added to it.") if cargo == "TiresWheels" else
                         _("Documents go with the other goods: no separate type 'Documents' is needed. The weight "
                           "of the documents is added to the weight of the waybill."))
        if cargo == "Documents" and by_goods:
            goods_kg = self._np_weight_in_kg(self.np_goods_weight)
            if goods_kg <= 1 + 1e-9:
                notes.append(_("The weight is the nearest step (0.1 / 0.5 / 1 kg) not below the weight of the "
                               "goods, %s kg.", np_utils.format_number(self.env, goods_kg, 2)))
        if cargo == "TiresWheels" and any(not row.np_tires_wheels_id for row in self.np_cargo_detail_ids):
            for name in found["tires_missing"]:
                warnings.append(_(
                    "No kind of tires/wheels is set for '%s', neither on the product nor in its category. Choose "
                    "the kind in the table by hand or set it on the product or the category.", name))
            for name in found["tires_not_found"]:
                warnings.append(_(
                    "The kind '%s' of the product is not in the directory of the test mode: choose the kind in "
                    "the table by hand.", name))
        return notes, warnings

    def _np_cargo_source_text(self, source):
        if isinstance(source, str):
            return _("The cargo type is set by the goods of the order.")
        return _("The cargo type is set by the category '%s'.", source.name)

    @api.depends("np_cargo_type", "np_total_weight")
    def _compute_np_documents_weight(self):
        for wiz in self:
            wiz.np_documents_weight = (
                wiz._np_documents_weight_value() if wiz.np_cargo_type == "Documents" else False)

    @api.depends("np_cargo_type", "np_total_weight", "np_cod", "np_package_type_id", "np_volume",
                 "np_delivery_kind", "np_warehouse_id", "np_declared_value", "np_sender_warehouse_id",
                 "np_cargo_detail_ids", "np_cargo_detail_ids.np_tires_wheels_id", "np_cargo_detail_ids.np_amount",
                 "np_seat_ids", "np_seat_ids.np_weight", "np_seat_ids.np_length_cm", "np_seat_ids.np_width_cm",
                 "np_seat_ids.np_height_cm", "np_seat_ids.np_package_type_id")
    def _compute_np_cargo_warning(self):
        for wiz in self:
            wiz.np_cargo_warning = wiz._np_is_active() and wiz._np_cargo_warning() or False

    @api.depends("order_id", "carrier_id", "np_sender_warehouse_id")
    def _compute_np_sender_note(self):
        for wiz in self:
            wiz.np_sender_note = wiz._np_is_active() and wiz._np_from_postomat_note() or False
            wiz.np_from_postomat = bool(wiz._np_is_active() and wiz._np_from_postomat())

    # ---- 'From': the sender point ----

    def _np_initial_sender_point(self, chosen=None):
        """Point shown when the window opens: the point of the waybill of the order (it can be changed while
        the waybill can be), else the one chosen for the order, else the point of the delivery method."""
        self.ensure_one()
        payload = self._np_waybill_payload()
        if payload is not None:
            return self.carrier_id._np_sender_point(payload)
        return chosen or self.carrier_id.np_sender_warehouse_id

    @api.depends("np_sender_warehouse_id", "carrier_id")
    def _compute_np_sender_place(self):
        """Type and city follow the chosen point; without a point they stay (the manager is choosing)."""
        for wiz in self:
            point, carrier = wiz.np_sender_warehouse_id, wiz.carrier_id
            if not wiz._np_is_active():
                wiz.update({"np_sender_kind": False, "np_sender_city_id": False, "np_sender_saved_id": False})
                continue
            kinds = dict(const.SENDER_KINDS)
            wiz.np_sender_kind = (point.kind if point.kind in kinds
                                  else wiz.np_sender_kind or carrier.np_sender_kind or "branch")
            wiz.np_sender_city_id = point.city_id or wiz.np_sender_city_id or carrier.np_sender_city_id
            wiz.np_sender_saved_id = point if point in carrier._np_sender_points() else False

    @api.depends("carrier_id")
    def _compute_np_sender_saved(self):
        for wiz in self:
            points = wiz.carrier_id._np_sender_points() if wiz._np_is_active() else self.env["np.warehouse"]
            wiz.np_sender_saved_ids = points
            wiz.np_has_sender_points = len(points) > 1

    @api.onchange("np_sender_saved_id")
    def _onchange_np_sender_saved_id(self):
        if self.np_sender_saved_id and self.np_sender_saved_id != self.np_sender_warehouse_id:
            self.np_sender_warehouse_id = self.np_sender_saved_id

    @api.onchange("np_sender_kind", "np_sender_city_id")
    def _onchange_np_sender_kind_city(self):
        point = self.np_sender_warehouse_id
        if point and (point.kind != self.np_sender_kind or point.city_id != self.np_sender_city_id):
            self.np_sender_warehouse_id = False

    def _np_sender_city(self):
        # the city chosen in 'From' counts even before a point of that city is chosen
        if self._np_sender_payload() is None and self.np_sender_city_id:
            return self.np_sender_city_id
        return super()._np_sender_city()

    def _np_package_fits(self, package, kind):
        """True when the box suits the packaging kind: an own box (no carrier) or a Nova Poshta box of
        the data mode (test / production) of this carrier."""
        self.ensure_one()
        if not package:
            return False
        if kind == "np":
            return (package.package_carrier_type == "novaposhta"
                    and bool(package.np_prod_environment) == bool(self.carrier_id.prod_environment))
        return package.package_carrier_type in ("none", False)

    def _np_postomat_of(self, vals):
        """True when the rules of a parcel locker apply to the window values: they go to a parcel locker,
        or the delivery method sends from a parcel locker (then for any destination). An unknown address
        (no branch chosen yet) is not a parcel locker: the warnings of a parcel locker still check the box
        later."""
        if self and self._np_is_active() and self._np_from_postomat():
            return True
        warehouse = vals.get("np_warehouse_id")
        return vals.get("np_delivery_kind") == "postomat" or bool(
            vals.get("np_delivery_kind") != "address" and warehouse and warehouse.kind == "postomat")

    def _np_pack_order_for(self, vals, group=None):
        """_np_pack_order of the order for these destination values (kind, branch / parcel locker)."""
        self.ensure_one()
        warehouse = vals.get("np_warehouse_id") if vals.get("np_delivery_kind") != "address" else False
        return self.order_id._np_pack_order(self.carrier_id, postomat=self._np_postomat_of(vals), group=group,
                                            warehouse=warehouse or None)

    def _np_pack_values(self, vals):
        """Window values of the automatic packing for these destination values: one place in the box
        fields, several places in the rows of the table."""
        self.ensure_one()
        order = self.order_id
        Package = self.env["stock.package.type"]
        result = self._np_pack_order_for(vals)
        multi = result["status"] == const.PACK_OK_MULTI
        package = result["seats"][0]["package"] if result["status"] == const.PACK_OK else Package
        seats = [self._np_pack_seat_values(seat) for seat in result["seats"]] if multi else []
        res = {
            "np_packaging_kind": self._np_kind_of_package(package),
            "np_package_type_id": package,
            "np_pack_status": result["status"],
            "np_pack_message": order._np_pack_message(result),
            "np_pack_package_id": package,
        }
        res.update(self._np_seat_rows_vals(seats))
        res["np_pack_seats_auto"] = self._np_seat_signature(seats) if multi else False
        return res

    @api.model
    def _np_pack_seat_values(self, seat):
        """A place of _np_pack_order as np.seat.mixin._np_values()."""
        return {"packaging_kind": "np" if seat["group"] == "np" else "own", "package": seat["package"],
                "dims_cm": list(seat["dims_cm"]), "goods_weight": seat["goods_weight"],
                "box_weight": seat["box_weight"] or 0.0, "weight": seat["weight"], "is_manual": False,
                "contents": seat["contents"]}

    @api.model
    def _np_seat_rows_vals(self, seats):
        """Window values for these places (np.seat.mixin._np_values() dicts): the rows of the table."""
        return {
            "np_seat_ids": [Command.clear()] + [Command.create({
                "sequence": number,
                "np_packaging_kind": seat["packaging_kind"],
                "np_package_type_id": seat["package"].id,
                "np_length_cm": seat["dims_cm"][0], "np_width_cm": seat["dims_cm"][1],
                "np_height_cm": seat["dims_cm"][2],
                "np_goods_weight": seat["goods_weight"], "np_box_weight": seat["box_weight"],
                "np_weight": seat["weight"], "np_is_manual": seat["is_manual"],
                "np_contents": {str(product.id): qty for product, qty in seat["contents"].items()},
            }) for number, seat in enumerate(seats, 1)],
            "np_seat_mode": len(seats) > 1,
            "np_pack_seats_auto": False,
        }

    @api.model
    def _np_seat_signature(self, seats):
        """What the manager can change in the places (box, packaging, size, weight, number of places):
        a list to compare the table with what the automatic packing put there."""
        return [[seat["package"].id or 0, seat["packaging_kind"] or "own",
                 *[round(d or 0.0, 1) for d in seat["dims_cm"]], round(seat["weight"] or 0.0, 3)]
                for seat in seats]

    def _np_suggest_package(self, kind=None):
        """Box of the automatic packing for the window as it is now (one place only): of the packaging
        kind `kind` only ('own' / 'np'), or of both groups by the priority of the delivery method (None)."""
        self.ensure_one()
        if not self._np_is_active():
            return self.env["stock.package.type"]
        result = self._np_pack_order_for(
            {"np_delivery_kind": self.np_delivery_kind, "np_warehouse_id": self.np_warehouse_id}, group=kind)
        return result["seats"][0]["package"] if result["status"] == const.PACK_OK else self.env["stock.package.type"]

    def _np_pack_untouched(self, any_cargo=False):
        """True while the window is as the automatic packing left it: the suggested places of the table,
        or the suggested box (of its packaging kind, with its dimensions), or no box, no dimensions and no
        places when nothing was suggested. any_cargo: also for 'Documents' (the box is still there when
        the cargo type has just been changed to it)."""
        self.ensure_one()
        if not self.np_pack_status or ((self.np_cargo_type or "Parcel") != "Parcel" and not any_cargo):
            return False
        rows = self._np_seat_signature([row._np_values() for row in self._np_table_places()])
        if self.np_pack_status == const.PACK_OK_MULTI:
            return rows == (self.np_pack_seats_auto or [])
        if rows:
            return False
        dims = (self.np_length_cm, self.np_width_cm, self.np_height_cm)
        if self.np_pack_status == const.PACK_OK:
            return bool(self.np_package_type_id == self.np_pack_package_id
                        and self.np_packaging_kind == self._np_kind_of_package(self.np_pack_package_id)
                        and all(abs(a - b) < 0.05 for a, b in zip(dims, self._np_box_dims_cm())))
        return not self.np_package_type_id and not any(dims)

    @api.depends("np_pack_message", "np_pack_status", "np_pack_package_id", "np_package_type_id",
                 "np_packaging_kind", "np_cargo_type", "np_length_cm", "np_width_cm", "np_height_cm",
                 "np_delivery_kind", "np_warehouse_id", "np_pack_seats_auto", "np_seat_ids",
                 "np_seat_ids.np_package_type_id", "np_seat_ids.np_packaging_kind", "np_seat_ids.np_weight",
                 "np_seat_ids.np_length_cm", "np_seat_ids.np_width_cm", "np_seat_ids.np_height_cm")
    def _compute_np_pack_show(self):
        """The packing message is shown while the window is as the packing left it; any change of
        the box, the packaging or the dimensions hides it (then only the usual hints speak). A box
        bigger than a parcel locker accepts never gets the message (the parcel locker warning is there)."""
        for wiz in self:
            show = bool(wiz.np_pack_message) and wiz._np_pack_untouched()
            if show and wiz.np_pack_status == const.PACK_OK and wiz._np_any_postomat():
                show = np_utils.dims_fit(wiz._np_box_dims_cm(), const.POSTOMAT_MAX_DIMS_CM)
            wiz.np_pack_show = show

    @api.onchange("np_delivery_kind", "np_warehouse_id", "np_saved_address_id", "np_sender_warehouse_id")
    def _onchange_np_pack_destination(self):
        """Branch / parcel locker / address changed (by hand or by a saved address): the suggestion is
        made again for the new destination, but only while the manager has not touched the box."""
        if not self._np_is_active() or not self._np_pack_untouched():
            return
        vals = {"np_delivery_kind": self.np_delivery_kind, "np_warehouse_id": self.np_warehouse_id}
        self.update(self._np_pack_values(vals))
        self._np_sync_single_row()
        self._np_refresh_description()

    # ---- places ----

    def _np_table_places(self):
        """Rows of the table that are places of their own: two rows or more. One row only mirrors the
        fields of the window (the one place), whatever the cargo type."""
        rows = self.np_seat_ids
        return rows if len(rows) > 1 else rows.browse()

    def _np_multi_seat_rows(self):
        rows = super()._np_multi_seat_rows()
        return rows if len(rows) > 1 else rows.browse()

    def _np_single_seat_values(self):
        """The one place of the box fields as np.seat.mixin._np_values() (it holds all the goods)."""
        self.ensure_one()
        contents = {}
        for line in self.order_id._np_pack_lines():
            contents[line.product_id] = contents.get(line.product_id, 0.0) + line.product_qty
        return {"packaging_kind": self.np_packaging_kind or "own", "package": self.np_package_type_id,
                "dims_cm": [self.np_length_cm, self.np_width_cm, self.np_height_cm],
                "goods_weight": self.np_goods_weight, "box_weight": self.np_box_weight,
                "weight": self.np_total_weight, "is_manual": False, "contents": contents}

    def _np_single_row_vals(self):
        """Values of row 1 of the table for the one place of the fields."""
        seat = self._np_single_seat_values()
        return {
            "sequence": 1, "np_packaging_kind": seat["packaging_kind"], "np_package_type_id": seat["package"].id,
            "np_length_cm": seat["dims_cm"][0], "np_width_cm": seat["dims_cm"][1],
            "np_height_cm": seat["dims_cm"][2], "np_goods_weight": seat["goods_weight"],
            "np_box_weight": seat["box_weight"], "np_weight": seat["weight"], "np_is_manual": False,
            "np_contents": {str(product.id): qty for product, qty in seat["contents"].items()},
        }

    def _np_sync_single_row(self):
        """One place of 'Parcel': row 1 of the table shows the fields of the window. Only the values that
        differ are written (an equal row changes nothing, so the onchanges stop)."""
        self.ensure_one()
        if (not self._np_is_active() or (self.np_cargo_type or "Parcel") not in const.CARGO_TYPES_SEATS
                or len(self.np_seat_ids) > 1):
            return
        vals = self._np_single_row_vals()
        row = self.np_seat_ids
        if not row:
            self.np_seat_ids = [Command.create(vals)]
            return
        changed = {}
        for name, value in vals.items():
            current = row[name]
            if isinstance(current, models.BaseModel):
                current = current.id
            if isinstance(value, float) or isinstance(current, float):
                if abs((current or 0.0) - (value or 0.0)) > 1e-6:
                    changed[name] = value
            elif (current or False) != (value or False):
                changed[name] = value
        if changed:
            row.update(changed)

    def _np_single_from_row(self, row):
        """The only row of the table is the one place: its values go to the fields of the window. A row
        that held a part of the goods or none (a place added by hand, left after removing the others) holds
        all of them now: its weight becomes the goods + its box, a weight typed in it is not kept."""
        goods = self._np_single_row_vals()["np_contents"]
        if self.np_cargo_type == "Pallet":
            # a pallet: its weight is typed by hand and stays, the goods are only its contents
            if row.np_is_manual or (row.np_contents or {}) != goods:
                row.update({"np_is_manual": False, "np_contents": goods})
        elif row.np_is_manual or (row.np_contents or {}) != goods:
            row.update({"np_is_manual": False, "np_contents": goods, "np_goods_weight": self.np_goods_weight,
                        "np_weight": round(self.np_goods_weight + row.np_box_weight, 3)})
        if (self.np_packaging_kind or "own") != (row.np_packaging_kind or "own"):
            self.np_packaging_kind = row.np_packaging_kind or "own"
        if self.np_package_type_id != row.np_package_type_id:
            self.np_package_type_id = row.np_package_type_id
        # after the box (it recomputes these fields): the values of the row, the total weight last
        self.update({"np_length_cm": row.np_length_cm, "np_width_cm": row.np_width_cm,
                     "np_height_cm": row.np_height_cm, "np_box_weight": row.np_box_weight})
        self.np_total_weight = row.np_weight

    @api.onchange("np_packaging_kind", "np_package_type_id", "np_length_cm", "np_width_cm", "np_height_cm",
                  "np_goods_weight", "np_box_weight", "np_total_weight")
    def _onchange_np_single_place(self):
        """A field of the one place changed (a box suggested by the program, a recalculated weight):
        row 1 of the table follows it."""
        if self._np_is_active():
            self._np_sync_single_row()

    @api.onchange("np_seat_ids")
    def _onchange_np_seat_ids(self):
        """The table changed. Two rows or more: several places ('+ Add place' adds a place by hand after
        row 1, the one place). One row: the one place, its values go to the fields of the window. No row
        ('Parcel'): the only place is never removed, row 1 comes back from the fields. A waybill of one
        place that 'Update' cannot change keeps one place: a row added to it is removed (an editable waybill
        gets the places by InternetDocument.update). Changes of the places recalculate a shown rate."""
        if not self._np_is_active():
            return
        rows = self.np_seat_ids
        parcel = (self.np_cargo_type or "Parcel") in const.CARGO_TYPES_SEATS
        warning = None
        if len(rows) > 1 and self.np_seats_locked and not self.np_seat_mode:
            first = rows.filtered(lambda row: not row.np_is_manual)[:1] or rows[:1]
            self.np_seat_ids = first
            rows = first
            warning = {"warning": {"title": _("Nova Poshta"), "message": _(
                "The order already has a waybill: the number of places is not changed here."),
                "type": "notification"}}
        if len(rows) > 1:
            self.np_seat_mode = True
        elif rows and parcel:
            self.np_seat_mode = False
            self._np_single_from_row(rows)
        elif not rows:
            self.np_seat_mode = False
            self._np_sync_single_row()
        self._np_refresh_description()
        return warning or self._np_recalc_if_rated()

    def _np_reopen(self):
        """The same window again (after a button of the window that saved it)."""
        return {
            "name": self._np_window_title(),
            "type": "ir.actions.act_window",
            "view_mode": "form",
            "res_model": self._name,
            "res_id": self.id,
            "target": "new",
            "context": dict(self.env.context),
        }

    def action_np_repack(self):
        """'Recalculate automatically': the places of the automatic packing for the destination of the
        window; the changes of the manager in the places are dropped. Only the table of the window
        changes (no request to Nova Poshta, nothing written to the order before the confirmation);
        on a live waybill only while it can be changed (the button is hidden otherwise)."""
        self.ensure_one()
        if self._np_is_active() and not self.np_seats_locked and self.np_cargo_type == "Parcel":
            self.update(self._np_pack_values(
                {"np_delivery_kind": self.np_delivery_kind, "np_warehouse_id": self.np_warehouse_id}))
            self._np_sync_single_row()
            self._np_refresh_description()
        return self._np_reopen()

    def _compute_np_seats_locked(self):
        for wiz in self:
            wiz.np_has_waybill = bool(wiz._np_is_active() and wiz._np_order_waybills())
            wiz.np_seats_locked = wiz.np_has_waybill and not wiz._np_editable_waybill()

    @api.depends("np_seat_ids", "np_seat_ids.np_is_manual", "np_seat_ids.np_weight", "np_cargo_type",
                 "np_delivery_kind", "np_warehouse_id", "np_seat_mode", "np_sender_warehouse_id")
    def _compute_np_seat_warning(self):
        """Yellow texts about the places: places added by hand, places of a cargo that is not 'Parcel'."""
        for wiz in self:
            messages = []
            rows = list(wiz._np_table_places()) if wiz._np_is_active() else []
            seated = (wiz.np_cargo_type or "Parcel") in const.CARGO_TYPES_SEATS
            if rows and not seated:
                messages.append(_(
                    "Several places are only for the cargo types 'Parcels and cargo' and 'Pallets'. One place "
                    "is sent; the places of the table are removed on 'Add'."))
            elif rows and wiz.np_cargo_type != "Pallet":
                manual = [str(n) for n, row in enumerate(rows, 1) if row.np_is_manual]
                if len(manual) == 1:
                    messages.append(_(
                        "Place %(number)s was added by hand and is not linked to goods. Enter the box or the "
                        "size and the weight yourself. This is only a warning: the waybill can be created.",
                        number=manual[0]))
                elif manual:
                    messages.append(_(
                        "Places %(numbers)s were added by hand and are not linked to goods. Enter the box or "
                        "the size and the weight yourself. This is only a warning: the waybill can be created.",
                        numbers=", ".join(manual)))
            if wiz._np_is_active() and seated:
                empty = [str(n) for n, row in enumerate(wiz.np_seat_ids, 1) if row.np_weight <= 0]
                if empty:
                    messages.append(_(
                        "The weight of the place is 0 (places: %(numbers)s). The table shows the Nova Poshta "
                        "minimum of 0.1 kg, but 'Add' and 'Get rate' will refuse a place without a weight: "
                        "enter it.", numbers=", ".join(empty)))
            wiz.np_seat_warning = "\n".join(messages) or False

    def _np_check_seats(self):
        """Errors of the places before 'Add' / 'Get rate' (nothing goes to Nova Poshta with them)."""
        self.ensure_one()
        rows = self._np_multi_seat_rows() if self._np_is_active() else None
        if not rows:
            return
        if self._np_any_postomat() and len(rows) > 1:
            raise UserError(self._np_postomat_seats_text(
                len(rows), sender=self._np_from_postomat() and not self._np_is_postomat()))
        empty = [str(n) for n, row in enumerate(rows, 1) if row.np_weight <= 0]
        if empty:
            raise UserError(_("Enter the weight of the places: %s.", ", ".join(empty)))

    def _np_has_typed_dims(self):
        """Dimensions typed by hand (an own box without a chosen box): the default box must not replace them."""
        return bool(self.np_packaging_kind != "np"
                    and any((self.np_length_cm, self.np_width_cm, self.np_height_cm)))

    @api.model
    def _np_kind_of_package(self, package):
        return "np" if package.package_carrier_type == "novaposhta" else "own"

    def _np_order_goods_total(self):
        """Order total without delivery lines (default cash on delivery amount)."""
        self.ensure_one()
        return self.order_id._np_goods_total()

    @api.depends("order_id", "carrier_id")
    def _compute_np_goods_weight(self):
        for wiz in self:
            if not wiz._np_is_active():
                wiz.np_goods_weight = 0.0
            elif wiz._np_reuse_order() and not wiz.order_id.recompute_delivery_price:
                wiz.np_goods_weight = wiz.order_id.np_goods_weight
            else:
                # tires and wheels with the kinds of the goods (19.0.1.55.0): the weight of the directory, as
                # after choosing the kinds by hand (_np_apply_tires_weight)
                tires_kg = wiz._np_tires_weight_kg() if wiz.np_cargo_type == "TiresWheels" else None
                wiz.np_goods_weight = (wiz._np_weight_from_kg(tires_kg) if tires_kg is not None
                                       else wiz.order_id._np_goods_weight(wiz.carrier_id))

    @api.depends("np_package_type_id")
    def _compute_np_box(self):
        """Box weight and dimensions (cm) follow the chosen box; both stay editable by hand."""
        for wiz in self:
            package = wiz.np_package_type_id
            order = wiz.order_id
            if wiz._np_is_active() and order.np_package_type_id == package and wiz._np_reuse_order():
                # Keep values the user may have corrected by hand.
                wiz.np_box_weight = order.np_box_weight
                dims = [order.np_length_cm, order.np_width_cm, order.np_height_cm]
                if not any(dims):
                    dims = order._np_box_dims_cm()
            else:
                wiz.np_box_weight = package.base_weight
                dims = wiz._np_box_dims_cm()
            wiz.np_length_cm, wiz.np_width_cm, wiz.np_height_cm = dims

    @api.depends("np_length_cm", "np_width_cm", "np_height_cm")
    def _compute_np_volume(self):
        for wiz in self:
            dims = (wiz.np_length_cm, wiz.np_width_cm, wiz.np_height_cm)
            if all(dims):
                wiz.np_volume = round(dims[0] * dims[1] * dims[2] / 1_000_000, 6)
            elif wiz._np_is_active() and wiz._np_reuse_order() and not any(dims):
                wiz.np_volume = wiz.order_id.np_volume   # an order saved before the dimensions existed
            else:
                wiz.np_volume = 0.0

    @api.depends("np_goods_weight", "np_box_weight", "np_cargo_type")
    def _compute_np_total_weight(self):
        for wiz in self:
            order = wiz.order_id
            documents = wiz.np_cargo_type == "Documents"
            if (wiz._np_is_active() and wiz._np_reuse_order() and order.np_total_weight
                    and (order.np_cargo_type or "Parcel") == (wiz._np_cargo_code() or "Parcel")
                    and wiz.np_goods_weight == order.np_goods_weight
                    and wiz.np_box_weight == order.np_box_weight):
                wiz.np_total_weight = order.np_total_weight
            elif documents:
                # NP takes documents of 0.1 / 0.5 / 1 kg only: the nearest one up to the goods weight. Heavier
                # than 1 kg: the weight of the goods stays (no weight is chosen, the hint says "Parcels and
                # cargo"; before 19.0.1.55.0 it was 1 kg)
                goods_kg = wiz._np_weight_in_kg(wiz.np_goods_weight)
                wiz.np_total_weight = (wiz.np_goods_weight if goods_kg > 1 + 1e-9 else
                                       wiz._np_weight_from_kg(np_utils.snap_documents_weight(goods_kg)))
            else:
                wiz.np_total_weight = round(wiz.np_goods_weight + wiz.np_box_weight, 3)

    @api.depends("np_total_weight", "np_warehouse_id", "np_delivery_kind", "np_cargo_type", "np_sender_warehouse_id",
                 "np_seat_ids", "np_seat_ids.np_weight", "np_seat_ids.np_length_cm", "np_seat_ids.np_width_cm",
                 "np_seat_ids.np_height_cm", "np_seat_ids.np_package_type_id")
    def _compute_np_weight_warning(self):
        for wiz in self:
            wiz.np_weight_warning = wiz._np_is_active() and wiz._np_weight_warning() or False

    @api.depends("np_cargo_type", "np_length_cm", "np_width_cm", "np_height_cm",
                 "np_packaging_kind", "np_package_type_id", "carrier_id",
                 "order_id.order_line.product_id", "order_id.order_line.product_qty",
                 "order_id.order_line.is_delivery", "order_id.order_line.display_type",
                 "order_id.order_line.product_id.product_tmpl_id.np_item_length_cm",
                 "order_id.order_line.product_id.product_tmpl_id.np_item_width_cm",
                 "order_id.order_line.product_id.product_tmpl_id.np_item_height_cm",
                 "np_seat_ids", "np_seat_ids.np_weight", "np_seat_ids.np_length_cm", "np_seat_ids.np_width_cm",
                 "np_seat_ids.np_height_cm", "np_seat_ids.np_package_type_id", "np_seat_ids.np_contents")
    def _compute_np_fit_warning(self):
        for wiz in self:
            wiz.np_fit_warning = wiz._np_is_active() and wiz._np_fit_warning() or False

    def _np_fit_warning(self):
        """Hint when the goods may not fit the box of the window (own dimensions or the Nova Poshta box).

        Three checks, no allowance: the total volume of the goods is bigger than the box (100 %, the 80 %
        of the automatic packing is not applied to a box chosen by hand); one item is longer than the box
        (sorted sides compared, so turning is allowed); the items of one product do not fit in rows
        (np_utils.grid_count, the same check as the automatic packing; equal products of several lines
        are added up; not shown when the item does not fit at all: the size message says it). Only goods
        with all three dimensions count; services, delivery lines and notes are skipped; the quantity is
        in the unit of the product (`product_qty`). Information only: nothing is blocked.
        """
        self.ensure_one()
        if (self.np_cargo_type or "Parcel") != "Parcel":
            return False   # no box: documents, pallets, tires and wheels
        rows = self._np_multi_seat_rows()
        if not rows:
            box = [self.np_length_cm, self.np_width_cm, self.np_height_cm]
            lines = self.order_id._np_pack_lines()
            return self._np_fit_parts(box, [(line.product_id, line.product_qty) for line in lines])
        # several places: every place by its own goods (a place added by hand has none)
        texts = []
        for number, row in enumerate(rows, 1):
            text = self._np_fit_parts(row._np_dims_cm(), list(row._np_contents().items()))
            if text:
                texts.append(_("Place %(number)s: %(text)s", number=number, text=text))
        return "\n".join(texts) or False

    def _np_fit_parts(self, box, goods):
        """Text of the three checks for one box (size in cm) and its goods [(product, qty)], or False."""
        if not all(d > 0 for d in box):
            return False
        known = total = 0
        qty_by_product = {}
        volume = 0.0
        too_long = []
        box_sorted = sorted(box, reverse=True)
        for product_id, qty in goods:
            total += 1
            dims = product_id.product_tmpl_id._np_item_dims_cm()
            if not dims:
                continue
            known += 1
            volume += dims[0] * dims[1] * dims[2] * qty
            qty_by_product[product_id] = qty_by_product.get(product_id, 0.0) + qty
            if any(i > b for i, b in zip(sorted(dims, reverse=True), box_sorted)) \
                    and product_id not in too_long:
                too_long.append(product_id)
        if not known:
            return False
        box_volume = box[0] * box[1] * box[2]
        parts = []
        if volume > box_volume:
            parts.append(_(
                "Goods may not fit the box: ≈ %(goods)s cm³ of goods, the box is %(box)s cm³. "
                "Choose a bigger box or check the dimensions.",
                goods=formatLang(self.env, volume, digits=0), box=formatLang(self.env, box_volume, digits=0)))
        for product in too_long:
            item = sorted(product.product_tmpl_id._np_item_dims_cm(), reverse=True)
            # First side (biggest to smallest) that does not fit; the sides are compared in order.
            side, limit = next((i, b) for i, b in zip(item, box_sorted) if i > b)
            parts.append(_(
                "Product “%(product)s” (%(item)s cm) will not fit the box %(box)s cm: "
                "size %(a)s cm is bigger than %(b)s cm.",
                product=product.display_name,
                item=" × ".join(formatLang(self.env, d, digits=1) for d in item),
                box=" × ".join(formatLang(self.env, d, digits=1) for d in box_sorted),
                a=formatLang(self.env, side, digits=1), b=formatLang(self.env, limit, digits=1)))
        for product, qty in qty_by_product.items():
            if product in too_long:
                continue   # does not fit at all: the size message above is enough
            fits = np_utils.grid_count(product.product_tmpl_id._np_item_dims_cm(), box)
            if fits < math.ceil(qty - 1e-6):
                parts.append(_(
                    "Product “%(product)s”: by the calculation in rows the box holds %(fits)s pcs, "
                    "the order has %(qty)s pcs.",
                    product=product.display_name, fits=fits,
                    qty=np_utils.format_number(self.env, qty, 3, strip=True)))
        if parts and known < total:
            parts.append(_("Checked not for all goods (%(known)s of %(total)s).", known=known, total=total))
        return "\n".join(parts) or False

    # ---- user edits ----

    @api.onchange("np_city_id")
    def _onchange_np_city_id(self):
        if self.np_warehouse_id.city_id != self.np_city_id:
            self.np_warehouse_id = False
        if self.np_street_id.city_id != self.np_city_id:
            self.np_street_id = False

    @api.onchange("np_delivery_kind")
    def _onchange_np_delivery_kind(self):
        """A chosen branch of the other class (branch <-> parcel locker) is dropped.

        Odoo also runs this onchange when the window opens. An order saved before the class
        existed may hold a parcel locker under the kind "branch": while the kind and the
        branch are still as saved in the order, nothing is dropped.
        """
        order = self.order_id
        if self.np_warehouse_id == order.np_warehouse_id and self.np_delivery_kind == order.np_delivery_kind:
            return
        wanted = const.WAREHOUSE_KIND_OF_DELIVERY.get(self.np_delivery_kind)
        if wanted and self.np_warehouse_id and self.np_warehouse_id.kind != wanted:
            self.np_warehouse_id = False

    @api.onchange("np_cargo_type")
    def _onchange_np_cargo_type(self):
        """Documents: no box, the weight is one of three values (the rows go away on 'Add'). Pallets, tires
        and wheels: no box and no packaging, one place with the weight of the goods (tires: of the directory)
        and empty dimensions. Leaving 'Parcels and cargo' remembers whether the box / places were the
        automatic ones: back on 'Parcels and cargo' the packing is made again then (nothing of the manager
        is lost)."""
        cargo = self.np_cargo_type
        if not cargo:
            return
        rows = self._np_table_places()
        active = self._np_is_active()
        if cargo != "Parcel" and active and not self.np_pack_resettable:
            self.np_pack_resettable = self._np_pack_untouched(any_cargo=True)
        if cargo == "Documents":
            self.np_packaging_kind = "own"
            self.np_package_type_id = False
        elif cargo in ("Pallet", "TiresWheels"):
            self.np_packaging_kind = "own"
            self.np_package_type_id = False
            self.update({"np_length_cm": 0.0, "np_width_cm": 0.0, "np_height_cm": 0.0, "np_box_weight": 0.0,
                         "np_seat_mode": False})
            if rows:
                self.np_seat_ids = [Command.clear()]
            if cargo == "TiresWheels":
                if not self.np_cargo_detail_ids:
                    self.update(self._np_cargo_detail_rows_vals([self._np_new_cargo_detail()]))
                if active:
                    self._np_apply_tires_weight()
            else:
                self.np_total_weight = self.np_goods_weight
        elif (active and not self._np_order_waybills()
              and (self.np_pack_resettable or self._np_pack_untouched())):
            # 'Parcels and cargo' again while the manager changed nothing: the automatic packing again
            self.update(self._np_pack_values(
                {"np_delivery_kind": self.np_delivery_kind, "np_warehouse_id": self.np_warehouse_id}))
        elif not self.np_package_type_id and not self._np_has_typed_dims() and not rows:
            package = self._np_suggest_package()
            self.np_packaging_kind = self._np_kind_of_package(package)
            self.np_package_type_id = package
        if cargo == "Parcel":
            self.np_pack_resettable = False
        if active:
            self._np_sync_single_row()
            self._np_refresh_description()
        return self._np_recalc_if_rated()

    @api.onchange("np_documents_weight")
    def _onchange_np_documents_weight(self):
        if self.np_cargo_type == "Documents" and self.np_documents_weight:
            self.np_total_weight = self._np_weight_from_kg(float(self.np_documents_weight))
        return self._np_recalc_if_rated()

    @api.onchange("np_packaging_kind")
    def _onchange_np_packaging_kind(self):
        """Own box <-> Nova Poshta packaging: a box of the other kind is dropped and the automatic
        packing suggests a box of the new kind only, if one fits. Only for 'Parcels and cargo' (documents,
        pallets, tires and wheels have no box) and only for Nova Poshta."""
        if not self._np_is_active() or (self.np_cargo_type or "Parcel") != "Parcel":
            return
        kind = self.np_packaging_kind or "own"
        if self.np_package_type_id and not self._np_package_fits(self.np_package_type_id, kind):
            self.np_package_type_id = self._np_suggest_package(kind)
            if not self.np_package_type_id:
                # no box: nothing of the old one stays (dimensions are typed by hand for an own box)
                self.update({"np_length_cm": 0.0, "np_width_cm": 0.0, "np_height_cm": 0.0, "np_box_weight": 0.0})
        elif not self.np_package_type_id and not (kind == "own" and self._np_has_typed_dims()):
            self.np_package_type_id = self._np_suggest_package(kind)
            if not self.np_package_type_id and kind == "np":
                self.update({"np_length_cm": 0.0, "np_width_cm": 0.0, "np_height_cm": 0.0})

    @api.onchange("np_recipient_phone")
    def _onchange_np_recipient_phone(self):
        """A typed or pasted number ('+38 (067) 000-12-34', '067 000 12 34', '380…') becomes +380XXXXXXXXX;
        a number that is still wrong gets the format message at once (confirming the window refuses it)."""
        normalized = np_utils.normalize_phone(self.np_recipient_phone)
        if normalized:
            self.np_recipient_phone = normalized
        elif not np_utils.phone_is_empty(self.np_recipient_phone):
            return {"warning": {
                "title": _("Recipient phone"),
                "message": _("Phone must have the format +380XXXXXXXXX (10 digits after +38)."),
            }}

    @api.onchange("np_recipient_edrpou")
    def _onchange_np_recipient_edrpou(self):
        digits = np_utils.edrpou_digits(self.np_recipient_edrpou)
        if digits and digits != self.np_recipient_edrpou:
            self.np_recipient_edrpou = digits

    @api.depends("order_id", "np_recipient_type", "np_recipient_edrpou")
    def _compute_np_org_info(self):
        for wiz in self:
            order = wiz.order_id
            same = (wiz._np_is_active() and wiz._np_is_org() and order._np_is_org()
                    and np_utils.edrpou_digits(wiz.np_recipient_edrpou) == order.np_recipient_edrpou)
            wiz.np_recipient_org_name = order.np_recipient_org_name if same else False
            wiz.np_recipient_ownership = order.np_recipient_ownership if same else False

    @api.depends("order_id", "carrier_id", "np_recipient_type", "np_recipient_edrpou", "np_saved_contact_id",
                 "np_payer_type", "np_doc_payment_method")
    def _compute_np_recipient_hints(self):
        for wiz in self:
            error = type_hint = missing = noncash = False
            if wiz._np_is_active() and wiz._np_is_org():
                error = wiz._np_recipient_code_error()
                code = np_utils.edrpou_digits(wiz.np_recipient_edrpou)
                saved = wiz.np_saved_contact_id
                company, partner_code = wiz._np_partner_code()
                if (code and saved and not saved._np_org_book() and saved.recipient_type == const.RECIPIENT_ORG
                        and saved.edrpou == code):
                    type_hint = _("The type 'Organization' and the code are taken from the saved contact. "
                                  "You can change them.")
                elif code and company and code == partner_code:
                    type_hint = _("The customer is a company with an EDRPOU code, so 'Organization' is chosen. "
                                  "You can change it.")
                if company and not partner_code and not (wiz.np_recipient_edrpou or "").strip():
                    missing = _("The 'Tax ID' of the customer card is empty: enter the EDRPOU / RNOKPP code "
                                "here (it is not saved in the card).")
                if wiz.np_payer_type == "Recipient" and wiz.np_doc_payment_method == "NonCash":
                    noncash = _("Non-cash payment by the recipient is possible only if the recipient has a "
                                "contract with Nova Poshta.")
            wiz.np_recipient_code_error = error
            wiz.np_recipient_type_hint = type_hint
            wiz.np_recipient_code_missing = missing
            wiz.np_noncash_recipient_note = noncash

    @api.onchange("np_return_docs")
    def _onchange_np_return_docs(self):
        if self.np_return_docs:
            self.np_return_docs_description = self.np_return_docs_description or _("Documents")
            self.np_return_docs_payer = self.np_return_docs_payer or "Recipient"

    @api.depends("np_return_docs", "np_return_docs_description", "np_return_docs_payer", "order_id", "carrier_id")
    def _compute_np_return_docs_texts(self):
        for wiz in self:
            on = wiz._np_is_active() and wiz.np_return_docs
            wiz.np_return_docs_counter = "%s / %s" % (len(wiz.np_return_docs_description or ""),
                                                      const.RETURN_DOCS_DESCRIPTION_MAX_LEN)
            wiz.np_return_docs_missing = bool(on and not np_utils.clean_description(
                wiz.np_return_docs_description, const.RETURN_DOCS_DESCRIPTION_MAX_LEN))
            payer = dict(self._fields["np_return_docs_payer"]._description_selection(self.env)).get(
                wiz.np_return_docs_payer or "Recipient")
            wiz.np_return_docs_text = _("Return delivery of documents, payer — %s", payer) if on else False
            wiz.np_return_docs_note = wiz.order_id._np_return_docs_note() if on else False

    def _np_check_return_docs(self):
        """'Add' / 'Update' refuse the return of documents without a description."""
        self.ensure_one()
        if self.np_return_docs_missing:
            raise UserError(_("Enter the description of the documents for the return delivery"))

    @api.onchange("np_cod")
    def _onchange_np_cod(self):
        if self.np_cod and not self.np_cod_amount:
            self.np_cod_amount = self._np_order_goods_total()

    # ---- rate ----

    @api.depends("np_payer_type", "np_cost_recipient_uah")
    def _compute_np_recipient_pays_note(self):
        for wiz in self:
            if wiz._np_is_active() and wiz.np_payer_type == "Recipient" and wiz.np_cost_recipient_uah:
                wiz.np_recipient_pays_note = _(
                    "Delivery is paid by the recipient on receipt, approx. %(amount)s UAH",
                    amount=formatLang(self.env, wiz.np_cost_recipient_uah))
            else:
                wiz.np_recipient_pays_note = False

    @api.depends("order_id", "carrier_id")
    def _compute_np_currency_warning(self):
        """The same text as in the blue message of the core after a rate; shown in yellow when the hints
        are off."""
        for wiz in self:
            wiz.np_currency_warning = (
                wiz.carrier_id._np_currency_warning(wiz.order_id) if wiz._np_is_active() else False)

    @api.depends("order_id", "carrier_id")
    def _compute_np_invoiced_warning(self):
        for wiz in self:
            lines = wiz._np_invoiced_delivery_lines() if wiz._np_is_active() else False
            wiz.np_invoiced_warning = _(
                "The delivery line is already invoiced: 'Update' keeps its price (%(price)s) in the order. "
                "The Nova Poshta data of the order and the waybill change as usual.",
                price=formatLang(self.env, lines[0].price_unit, currency_obj=wiz.order_id.currency_id),
            ) if lines else False

    @api.depends("np_cod", "np_cod_amount", "order_id", "carrier_id")
    def _compute_np_cod_hint(self):
        """The COD amount differs from the goods total: a created waybill keeps its amount, a typed one is
        kept too; the manager decides."""
        for wiz in self:
            wiz.np_cod_hint = False
            if not (wiz._np_is_active() and wiz.np_cod) or wiz._np_cod_amount_is_auto():
                continue
            currency = wiz.order_id.currency_id
            goods = currency.round(wiz._np_order_goods_total())
            if currency.is_zero(goods - wiz.np_cod_amount):
                continue
            values = {"amount": formatLang(self.env, wiz.np_cod_amount, currency_obj=currency),
                      "goods": formatLang(self.env, goods, currency_obj=currency)}
            if wiz._np_order_waybills():
                wiz.np_cod_hint = _(
                    "The cash on delivery amount (%(amount)s) is not the goods total (%(goods)s). The amount of "
                    "a created waybill does not change by itself: type the goods total here if it should.",
                    **values)
            else:
                wiz.np_cod_hint = _(
                    "The cash on delivery amount (%(amount)s) was typed by hand and is not the goods total "
                    "(%(goods)s).", **values)

    @api.depends("np_cod", "order_id", "carrier_id")
    def _compute_np_cod_waybill_note(self):
        for wiz in self:
            on = wiz._np_is_active() and wiz.np_cod and wiz.order_id
            wiz.np_cod_waybill_note = wiz.order_id._np_cod_note() if on else False

    @api.depends("np_cod", "np_cod_amount", "np_declared_value", "order_id", "carrier_id")
    def _compute_np_declared_cod_warning(self):
        """Same rule as before InternetDocument.save / update (carrier._np_check_declared_vs_cod), shown
        while typing: NP refuses a declared value below the cash on delivery amount."""
        for wiz in self:
            wiz.np_declared_cod_warning = False
            if not (wiz._np_is_active() and wiz.np_cod and wiz.np_cod_amount):
                continue
            carrier, order = wiz.carrier_id, wiz.order_id
            cost = carrier._np_declared_cost(order, {"declared": wiz.np_declared_value})
            cod = carrier._np_cod_amount_uah(order, wiz.np_cod_amount)
            if cost < cod:
                wiz.np_declared_cod_warning = _(
                    "The declared value (%(cost)s UAH) is less than the cash on delivery amount (%(cod)s UAH): "
                    "Nova Poshta will refuse the waybill.",
                    cost=formatLang(self.env, cost), cod=formatLang(self.env, cod))

    def _np_clear_costs(self):
        self.update({"np_cost_delivery": 0.0, "np_cost_pack": 0.0, "np_cost_cod": 0.0,
                     "np_cost_markup": 0.0, "np_cost_recipient_uah": 0.0})

    def _np_cod_amount_is_auto(self):
        """True when the COD amount follows the goods total: it was not typed by hand and the order has
        no waybill yet (the amount of a created waybill never changes by itself)."""
        self.ensure_one()
        if self._np_order_waybills():
            return False
        amount = self.np_cod_amount
        auto_values = [0.0, self._np_order_goods_total(), self.np_cod_amount_auto]
        order = self.order_id
        if self._np_reuse_order():
            if not order._np_cod_amount_is_manual():
                auto_values.append(order.np_cod_amount)
        currency = self.currency_id or order.currency_id
        return any(currency.is_zero(amount - value) for value in auto_values)

    def _get_delivery_rate(self):
        """Rate. Cash on delivery is the goods total only (never the delivery line), so one request is
        enough: an automatic amount is set to the goods total before it."""
        self.ensure_one()
        if not self._np_is_active():
            return super()._get_delivery_rate()
        if self.np_cod and self._np_cod_amount_is_auto():
            goods = self.order_id.currency_id.round(self._np_order_goods_total())
            self.update({"np_cod_amount": goods, "np_cod_amount_auto": goods})
        return self._np_rate_once()

    def _np_rate_once(self):
        self._np_clear_costs()
        carrier = self.carrier_id.with_context(
            order_weight=self.total_weight, np_rate_values=self._np_rate_values())
        vals = carrier.rate_shipment(self.order_id)
        if not vals.get("success"):
            self.update({"display_price": 0.0, "delivery_price": 0.0})
            return {"error_message": vals["error_message"]}
        parts = vals["np_breakdown"]
        self.np_rate_stale = False
        self.delivery_message = vals.get("warning_message", False)
        self.delivery_price = vals["price"]
        self.display_price = vals["carrier_price"]
        self.update({
            "np_cost_delivery": parts["delivery"],
            "np_cost_pack": parts["pack"],
            "np_cost_cod": parts["cod"],
            # What the margin of the delivery method (and taxes) added on top of the billed NP part.
            "np_cost_markup": self.currency_id.round(vals["carrier_price"] - vals["np_billed"]),
            "np_cost_recipient_uah": vals["np_delivery_uah"],
        })
        return {"no_rate": vals.get("no_rate", False)}

    @api.onchange("np_city_id", "np_delivery_kind", "np_package_type_id", "np_packaging_kind",
                  "np_goods_weight", "np_box_weight", "np_total_weight", "np_volume",
                  "np_length_cm", "np_width_cm", "np_height_cm",
                  "np_cod", "np_cod_amount", "np_payer_type", "np_backward_payer_type",
                  "np_declared_value", "np_sender_warehouse_id", "np_sender_city_id")
    def _onchange_np_rate_inputs(self):
        return self._np_recalc_if_rated()

    @api.onchange("np_cargo_detail_ids")
    def _onchange_np_cargo_detail_ids(self):
        """A row of 'Tires and wheels' changed: the weight of the directory again, the rate again."""
        if self._np_is_active() and self.np_cargo_type == "TiresWheels":
            self._np_apply_tires_weight()
        return self._np_recalc_if_rated()

    def _np_recalc_if_rated(self):
        """Recalculate the rate when a field that affects the price changes."""
        # Only after a first rate ("Get rate"); with the recipient paying the price itself is 0.
        if not self._np_is_active() or not (self.display_price or self.np_cost_delivery):
            return
        if not (self.np_city_id and self._np_rate_values()["weight_kg"] > 0):
            # the shown rate stays from the earlier values: no request can be made without them
            self.np_rate_stale = True
            return
        vals = self._get_delivery_rate()
        if vals.get("error_message"):
            self.np_rate_stale = True
            return {"warning": {"title": _("Nova Poshta"), "message": vals["error_message"],
                                "type": "notification"}}

    # ---- saving to the order ----

    def _np_save_to_order(self):
        for wiz in self:
            if not wiz._np_is_active():
                continue
            missing = wiz._np_missing_fields()
            if missing:
                raise UserError(_("Fill in the Nova Poshta fields: %s.", ", ".join(missing)))
            vals = {name: wiz[name] for name in NP_ORDER_FIELDS}
            vals["np_cargo_type"] = wiz._np_cargo_code() or wiz.np_cargo_type
            if wiz.np_delivery_kind == "address":
                vals["np_warehouse_id"] = False
            else:
                vals.update(np_street_id=False, np_house=False, np_flat=False,
                            np_address_note=False)
            if not wiz.np_cod:
                vals["np_cod_amount"] = 0.0
            vals["np_return_docs_description"] = (np_utils.clean_description(
                wiz.np_return_docs_description, const.RETURN_DOCS_DESCRIPTION_MAX_LEN)
                if wiz.np_return_docs else False) or False
            # the recipient: a private person has no code; another type or code drops the NP name of the
            # organization (the waybill of the new one brings its own)
            order = wiz.order_id
            vals["np_recipient_type"] = wiz.np_recipient_type or const.RECIPIENT_PERSON
            vals["np_recipient_edrpou"] = (
                (np_utils.edrpou_digits(wiz.np_recipient_edrpou) or wiz.np_recipient_edrpou)
                if wiz._np_is_org() else False)
            if ((vals["np_recipient_type"], vals["np_recipient_edrpou"] or False)
                    != (order.np_recipient_type or const.RECIPIENT_PERSON, order.np_recipient_edrpou or False)):
                vals.update(np_recipient_org_name=False, np_recipient_ownership=False)
            # the order keeps a point only when it is not the point of the delivery method (empty: that
            # point, also after the setting changes); after an accepted update of the waybill (19.0.1.53.0)
            # the order gets the point of the window too; without a chosen point the order keeps its own
            if not vals["np_sender_warehouse_id"] and wiz._np_order_waybills():
                vals.pop("np_sender_warehouse_id")
            elif vals["np_sender_warehouse_id"] == wiz.carrier_id.np_sender_warehouse_id:
                vals["np_sender_warehouse_id"] = False
            vals.update({name: wiz[name] for name in NP_DOC_FIELDS})
            vals = wiz._convert_to_write(vals)
            # an automatic COD amount follows the goods total until the waybill is created
            vals["np_cod_amount_auto"] = (
                wiz.np_cod_amount if wiz.np_cod and wiz._np_cod_amount_is_auto() else 0.0)
            # places (see sale.order._np_seat_write_vals): the rows of the table for 'Parcels and cargo' and
            # 'Pallets'; else one place in the fields above and no place records (documents, tires)
            rows = wiz._np_multi_seat_rows()
            vals.update(wiz.order_id._np_seat_write_vals([row._np_values() for row in rows] if rows else []))
            # tires and wheels: the rows of the table; other cargo types have none
            vals.update(wiz.order_id._np_cargo_detail_write_vals(
                [row._np_values() for row in wiz.np_cargo_detail_ids] if wiz.np_cargo_type == "TiresWheels" else []))
            vals["np_cargo_goods_key"] = order._np_cargo_goods_key()
            wiz.order_id.write(vals)

    def _np_save_cod_fee(self):
        """Keep the COD fee (for the transfer breakdown) and the NP delivery price (tab 'Nova Poshta' of the
        order) of the shown calculation on the order."""
        for wiz in self.filtered(lambda w: w._np_is_active()):
            wiz.order_id.write({"np_cod_fee": wiz.np_cost_cod if wiz.np_cod else 0.0,
                                "np_cost_delivery": wiz.np_cost_delivery})

    def update_price(self):
        """'Get rate': a preview. Nothing goes to Nova Poshta but getDocumentPrice. With an editable
        waybill the order is not written either: it changes only after NP accepted the waybill change."""
        self._np_check_not_view_only()
        for wiz in self:
            wiz._np_check_send_date()
            wiz._np_check_phone()
            wiz._np_check_seats()
        preview = self.filtered(lambda w: w._np_is_active() and w._np_editable_waybill())
        (self - preview)._np_save_to_order()
        res = super().update_price()   # recalculates the rate and the np_cost_* lines
        (self - preview)._np_save_cod_fee()
        return res

    def button_confirm(self):
        """'Update'. With an editable waybill and values that differ from it, InternetDocument.update
        is sent first; the order and its delivery line are written only after NP accepted it.
        In the mode 'View only' nothing is written (the button is hidden there)."""
        self._np_check_not_view_only()
        for wiz in self:
            wiz._np_check_send_date()
            wiz._np_check_phone()
            wiz._np_check_seats()
            wiz._np_check_return_docs()
        picking = self._np_waybill_to_update() if len(self) == 1 else None
        if picking:
            return self._np_confirm_with_update(picking)
        # the customer's list: no waybill yet, or the window equals the editable waybill
        remember = self.filtered(lambda w: w._np_is_active() and (
            not w.order_id._np_waybill_pickings() or w._np_editable_waybill()))
        self._np_save_to_order()
        self._np_save_cod_fee()
        res = self._np_core_confirm()
        remember._np_remember_book()
        return res

    def _np_invoiced_delivery_lines(self):
        """Delivery lines of the order already (partly) invoiced: the window never changes them."""
        self.ensure_one()
        return self.order_id.order_line.filtered(lambda l: l.is_delivery and l.qty_invoiced)

    def _np_core_confirm(self):
        """The standard 'Update' (sets the delivery line), except for an order whose delivery line is
        already invoiced: the line and its price stay, the order keeps the delivery method and a message
        in the chatter tells the new price (the core would refuse the whole window instead, and after an
        accepted waybill change the order would not get the new values)."""
        keep = self.filtered(lambda w: w._np_is_active() and w._np_invoiced_delivery_lines())
        for wiz in keep:
            order = wiz.order_id
            lines = wiz._np_invoiced_delivery_lines()
            if any(not order.currency_id.is_zero(line.price_unit - wiz.delivery_price) for line in lines):
                order.message_post(body=_(
                    "The delivery line is already invoiced, its price %(old)s is kept. The new calculation "
                    "of the shipping window gives %(new)s.",
                    old=formatLang(self.env, lines[0].price_unit, currency_obj=order.currency_id),
                    new=formatLang(self.env, wiz.delivery_price, currency_obj=order.currency_id)))
            order.write({"carrier_id": wiz.carrier_id.id, "recompute_delivery_price": False,
                         "delivery_message": wiz.delivery_message})
        rest = self - keep
        return super(ChooseDeliveryCarrier, rest).button_confirm() if rest else None

    def _np_remember_book(self):
        """Find or save the address and the recipient of this window in the list of the order's
        delivery address. Never breaks the confirmation: an error only goes to the log."""
        for wiz in self:
            partner = wiz.order_id.partner_shipping_id
            if not partner:
                continue
            try:
                with self.env.cr.savepoint():
                    partner._np_remember_delivery(
                        contact=wiz._np_window_contact(), address=wiz._np_window_address())
            except Exception:
                _logger.warning("NP: the address / recipient of order %s was not saved for partner %s",
                                wiz.order_id.name, partner.id, exc_info=True)

    # ---- changing the waybill ('Update') ----

    def _np_waybill_to_update(self):
        """The order's waybill when 'Update' must send this window to Nova Poshta, else empty.
        Values Nova Poshta would refuse raise UserError here, before anything is sent."""
        self.ensure_one()
        picking = self._np_editable_waybill()
        if not picking:
            return picking
        missing = self._np_missing_fields()
        if missing:
            raise UserError(_("Fill in the Nova Poshta fields: %s.", ", ".join(missing)))
        self._np_check_sender_change(picking)
        props = self.carrier_id._np_update_props(picking, self)
        names = self._np_recipient_names()
        if props == picking._np_payload_dict() and names[0] == names[1]:
            return picking.browse()   # nothing differs: the window works as before
        return picking

    def _np_new_recipient(self):
        """(Recipient, ContactRecipient) for the name typed here: Counterparty.save, or the recipient
        created by an earlier 'Update' of this window with the same name and phone."""
        self.ensure_one()
        key = "|".join([self._np_recipient_names()[1], np_utils.normalize_phone(self.np_recipient_phone) or ""])
        if key == self.np_new_recipient_key and self.np_new_recipient_ref and self.np_new_contact_ref:
            return self.np_new_recipient_ref, self.np_new_contact_ref
        ref, contact, organization = self.carrier_id._np_create_recipient(self)
        self.write({"np_new_recipient_key": key, "np_new_recipient_ref": ref, "np_new_contact_ref": contact,
                    "np_new_org_name": organization.get("name") or False,
                    "np_new_org_ownership": organization.get("ownership") or False})
        return ref, contact

    def _np_new_address(self, recipient_ref):
        """The recipient's address typed here: Address.save, or the one created by an earlier 'Update'
        of this window for the same recipient and address (see _np_create_address)."""
        self.ensure_one()
        carrier = self.carrier_id
        data = carrier._np_address_data(self)
        key = "|".join([recipient_ref or ""] + [(data[k] or "").casefold()
                                                for k in ("street_ref", "house", "flat", "note")])
        if key == self.np_new_address_key and self.np_new_address_ref:
            return dict(data, recipient=recipient_ref, ref=self.np_new_address_ref)
        address = carrier._np_create_address(self, recipient_ref)
        self.write({"np_new_address_key": key, "np_new_address_ref": address["ref"]})
        return address

    def _np_confirm_with_update(self, picking):
        """Send the change, then write the order. A refusal or an unclear answer does not raise: the
        window opens again with the error (so a recipient created for it is kept for the next try),
        the order and the stored waybill data stay as they were."""
        self.ensure_one()
        carrier = self.carrier_id
        names = self._np_recipient_names()
        # Status first (Edit = false, no longer 'Created'): nothing is sent then, not even a new recipient.
        # Not asked when there is nothing to send (e.g. only the order number switched off).
        if names[0] != names[1] or not carrier._np_same_request(
                carrier._np_update_props(picking, self), picking._np_payload_dict()):
            blocked = picking._np_refresh_before_update(carrier)
            if blocked:
                return self._np_reopen_with_error(blocked)
        try:
            recipient = self._np_new_recipient() if names[0] != names[1] else None
        except UserError as e:   # e.g. no organization with this code: nothing was sent yet
            return self._np_reopen_with_error(e.args[0])
        props = carrier._np_update_props(picking, self, recipient)
        address = None
        if props.get("RecipientAddress") == const.PENDING_ADDRESS:
            # a new recipient or another address: a new Address.save (NP does not change a used one)
            address = self._np_new_address(props.get("Recipient"))
            props = carrier._np_update_props(picking, self, recipient, address)
        self.np_update_error = False
        try:
            with self.env.cr.savepoint():
                result = carrier._np_update_one(picking, props, names if recipient else None, address)
        except NpUpdateUnclear as e:
            # not silence: the transfer keeps a note that NP may differ from Odoo
            picking.sudo().message_post(body=e.args[0])
            return self._np_reopen_with_error(e.args[0])
        except NpDocumentPrinted as e:
            picking.sudo().np_edit_blocked = True   # after the rollback of the savepoint: it stays
            picking.sudo().message_post(body=e.args[0])
            return self._np_reopen_with_error(e.args[0])
        except NpUpdateRefused as e:
            # the answer of NP with its codes stays on the transfer (codes for development notes)
            picking.sudo().message_post(body=e.args[0])
            return self._np_reopen_with_error(e.args[0])
        except UserError as e:
            return self._np_reopen_with_error(e.args[0])
        order_error = self._np_save_order_after_update(picking)
        if recipient and not order_error:
            # the order now holds the new recipient: the name Nova Poshta gave for an organization
            self.order_id._np_set_org_info({"name": self.np_new_org_name, "ownership": self.np_new_org_ownership}
                                           if self._np_is_org() else {})
        self._np_remember_book()   # NP accepted the change
        if order_error:
            picking.sudo().message_post(body=_(
                "The sales order and its delivery line could not be updated with the new values: %s",
                order_error))
        return self._np_update_notification(picking, result, order_error)

    def _np_save_order_after_update(self, picking):
        """NP accepted the change: the window values go to the order and the delivery line is set,
        as 'Update' always does. Returns the error text, else False; an error never undoes the
        change already stored for the waybill."""
        try:
            with self.env.cr.savepoint():
                self._np_save_to_order()
                self._np_save_cod_fee()
                self._np_core_confirm()
        except (UserError, ValidationError, AccessError) as e:
            return e.args[0]
        order = self.order_id
        # the fee of the waybill follows its cash on delivery (as when the waybill is created)
        picking.sudo().np_cod_fee = (
            self.carrier_id._np_from_order_currency(order, order.np_cod_fee) if order.np_cod else 0.0)
        return False

    def _np_reopen_with_error(self, message):
        self.np_update_error = message
        return {
            "name": self._np_window_title(),
            "type": "ir.actions.act_window",
            "view_mode": "form",
            "res_model": self._name,
            "res_id": self.id,
            "target": "new",
            "context": dict(self.env.context),
        }

    def _np_update_notification(self, picking, result, order_error):
        message = _("Waybill %s changed in Nova Poshta.", picking.np_ttn_number)
        if result["after_timeout"]:
            message += " " + _("Nova Poshta did not answer in time, the check shows the change was applied.")
        if order_error:
            message += "\n" + _("The sales order and its delivery line could not be updated with the new "
                                "values: %s", order_error)
        else:
            message += "\n" + _("The order and its delivery line are updated.")
        if result["cod_problem"]:
            message += "\n" + result["cod_problem"]
        if result["warnings"]:
            message += "\n" + _("Nova Poshta shows other data than was sent, see the chatter of the transfer.")
        kind = "danger" if result["cod_problem"] else (
            "warning" if result["warnings"] or order_error else "success")
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "type": kind,
                "message": message,
                "sticky": kind != "success",
                "next": {"type": "ir.actions.act_window_close"},
            },
        }
