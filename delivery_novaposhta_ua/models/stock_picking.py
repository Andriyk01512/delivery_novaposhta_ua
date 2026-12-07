import json
import logging
from datetime import timedelta

from odoo import _, api, fields, models
from odoo.exceptions import UserError

from . import np_constants as const
from . import np_utils
from .np_api_client import scrub_secret

_logger = logging.getLogger(__name__)


class StockPicking(models.Model):
    _name = "stock.picking"
    _inherit = ["stock.picking", "np.hints.mixin"]

    np_ttn_number = fields.Char(string="NP waybill number", copy=False, readonly=True, index=True)
    np_ttn_ref = fields.Char(string="NP document Ref", copy=False, readonly=True)
    np_doc_payload = fields.Text(
        string="NP waybill data sent", copy=False, readonly=True,
        help="JSON of the last InternetDocument.save/update request (no API key). "
             "Editing the waybill starts from it.")
    # Delivery to an address: what the waybill holds (street Ref and name, house, apartment, comment,
    # recipient Ref, address Ref of Address.save). Not sent to NP; tells without a request whether the
    # address changed, and the address Ref is used again while it did not (see _np_address_data).
    np_doc_address = fields.Text(string="NP waybill address", copy=False, readonly=True)
    np_state = fields.Selection(const.NP_STATES, string="NP status", copy=False, readonly=True)
    # Sticky: set when NP said the waybill cannot be changed (Edit = false in getStatusDocuments, or the
    # answer "Document is already printed" to update); a later Edit = true does not clear it. Cleared only
    # when the waybill of this transfer is deleted or created again.
    np_edit_blocked = fields.Boolean(
        string="NP does not allow changing the waybill", copy=False, readonly=True,
        help="Nova Poshta said this waybill cannot be changed any more (its label is printed or it is "
             "accepted). The waybill is not sent to update from Odoo.")
    np_status_code = fields.Char(string="NP status code", copy=False, readonly=True)
    np_status_text = fields.Char(string="NP status text", copy=False, readonly=True)
    np_cost_on_site = fields.Float(
        string="NP delivery, UAH", copy=False, readonly=True,
        help="Price of the waybill calculated by Nova Poshta (CostOnSite).")
    np_cod_fee = fields.Float(
        string="NP cash on delivery fee, UAH", copy=False, readonly=True,
        help="Cash on delivery fee from the order calculation (getDocumentPrice) at the moment "
             "the waybill was created. Zero without cash on delivery.")
    np_cost_total = fields.Float(
        string="NP total, UAH", compute="_compute_np_cost_total",
        help="What Nova Poshta charges: delivery plus cash on delivery fee.")
    # The day (Kyiv) and, once getStatusDocuments gave it, the moment (UTC) of the planned delivery
    np_estimated_date = fields.Date(string="Expected delivery date", copy=False, readonly=True)
    np_scheduled_delivery = fields.Datetime(string="NP planned delivery time", copy=False, readonly=True)
    np_delivery_expected = fields.Char(string="Expected delivery", compute="_compute_np_delivery_expected")
    np_status_date = fields.Datetime(string="NP status updated", copy=False, readonly=True)
    np_cod_state = fields.Selection(
        const.NP_COD_STATES, string="NP cash on delivery", copy=False, readonly=True,
        help="Indicator only: where the cash on delivery money is. Derived from the status code "
             "(11 = paid out) and the parcel state; invoices and payments are not touched.")
    np_cod_gm_status = fields.Char(
        string="NP money transfer status", copy=False, readonly=True,
        help="LastTransactionStatusGM as Nova Poshta sent it (shown as is, not interpreted).")
    np_cod_gm_amount = fields.Float(
        string="NP money transfer amount, UAH", copy=False, readonly=True,
        help="LastAmountTransferGM as Nova Poshta sent it.")
    np_redelivery_number = fields.Char(
        string="Back-delivery waybill", copy=False, readonly=True,
        help="RedeliveryNum: the waybill of the back delivery, if Nova Poshta created one.")
    np_linked_number = fields.Char(
        string="Waybill created on the basis", copy=False, readonly=True,
        help="LastCreatedOnTheBasisNumber: the last waybill created on the basis of this one.")
    np_linked_type = fields.Char(string="Linked document type", copy=False, readonly=True)
    np_linked_status_code = fields.Char(string="Linked waybill status code", copy=False, readonly=True)
    np_linked_status_text = fields.Char(string="Linked waybill status", copy=False, readonly=True)
    np_linked_final = fields.Boolean(
        string="Linked waybill final", copy=False, readonly=True,
        help="The linked waybill reached a final status and is no longer checked.")
    np_redelivery_url = fields.Char(string="Back-delivery waybill link", compute="_compute_np_linked_urls")
    np_linked_url = fields.Char(string="Linked waybill link", compute="_compute_np_linked_urls")
    np_linked_arrived = fields.Boolean(
        string="Linked waybill is received", compute="_compute_np_linked_arrived",
        help="The linked waybill is received while the parcel is refused or on its way back.")
    np_status_changed = fields.Datetime(
        string="NP status code changed", copy=False, readonly=True,
        help="When the status code last changed (the waybill was created, or NP reported a new code). "
             "Waybills that stay unchanged longer than the polling limit are not polled any more.")
    np_status_final = fields.Boolean(
        string="NP final status", copy=False, readonly=True,
        help="The waybill reached a final status and is no longer checked.")
    np_print_label = fields.Boolean(related="picking_type_id.print_label")
    np_doc_weight = fields.Float(
        string="Weight in the waybill, kg", digits=(10, 3), compute="_compute_np_doc_weight",
        help="The weight really sent to Nova Poshta; the weight and the weight for shipping are "
             "calculated from the products of the transfer.")
    # 'Change waybill' (19.0.1.52.0): the button when the waybill can be changed, else the gray reason
    np_can_edit = fields.Boolean(compute="_compute_np_edit")
    np_edit_hint = fields.Char(string="Why the waybill cannot be changed", compute="_compute_np_edit")
    # partial shipment (19.0.1.56.0): the return of documents went with the first waybill of the order
    np_return_docs_note = fields.Char(string="Return of documents note", compute="_compute_np_return_docs_note")
    # partial shipment (19.0.1.59.0): the cash on delivery went with the first waybill of the order (yellow)
    np_cod_note = fields.Char(string="Cash on delivery note", compute="_compute_np_cod_note")
    # Scheduled status update (19.0.1.59.0): the last try of this waybill (the queue goes by it, so one
    # waybill that fails cannot hold the others) and the error of that try, if any.
    np_status_attempt = fields.Datetime(string="NP status last try", copy=False, readonly=True)
    np_status_error = fields.Char(string="NP status update error", copy=False, readonly=True)

    @api.depends("np_ttn_number", "sale_id.np_return_docs", "sale_id.picking_ids.np_ttn_number",
                 "sale_id.picking_ids.np_state", "sale_id.picking_ids.np_doc_payload")
    def _compute_np_return_docs_note(self):
        for picking in self:
            order = picking.sale_id
            sent = (order._np_return_docs_picking(exclude=picking)
                    if order and order.np_return_docs and not picking.np_ttn_number
                    and picking.carrier_id.delivery_type == "novaposhta" else False)
            picking.np_return_docs_note = _(
                "Return delivery of documents went with the first waybill of the order (%s): this waybill "
                "is made without it.", sent.np_ttn_number) if sent else False

    @api.depends("np_ttn_number", "sale_id.np_cod", "sale_id.picking_ids.np_ttn_number",
                 "sale_id.picking_ids.np_state", "sale_id.picking_ids.np_doc_payload")
    def _compute_np_cod_note(self):
        for picking in self:
            order = picking.sale_id
            sent = (order._np_cod_picking(exclude=picking)
                    if order and order.np_cod and picking.state not in ("done", "cancel")
                    and not picking.np_ttn_number and picking.carrier_id.delivery_type == "novaposhta" else False)
            picking.np_cod_note = _(
                "Cash on delivery (the whole amount) went with the first waybill of the order (%s): this waybill "
                "is made without it.", sent.np_ttn_number) if sent else False

    @api.depends("carrier_id.np_allow_edit", "carrier_id.delivery_type", "np_state", "np_ttn_ref",
                 "np_edit_blocked", "np_ttn_number", "np_doc_payload", "sale_id.picking_ids.np_ttn_number",
                 "sale_id.picking_ids.np_state")
    def _compute_np_edit(self):
        for picking in self:
            silent, hints = picking._np_edit_problems() if picking.carrier_id else (["-"], [])
            if not silent and not hints and picking.sale_id and len(picking.sale_id._np_waybill_pickings()) > 1:
                hints = [picking.sale_id._np_several_waybills_text()]
            picking.np_can_edit = not silent and not hints
            picking.np_edit_hint = hints[0] if hints and not silent else False

    @api.depends("np_doc_payload")
    def _compute_np_doc_weight(self):
        """Weight of the stored waybill data (after an edit, the edited one); 0 without it."""
        for picking in self:
            picking.np_doc_weight = np_utils.parse_cost(picking._np_payload_dict().get("Weight"))

    @api.depends("np_redelivery_number", "np_linked_number")
    def _compute_np_linked_urls(self):
        for picking in self:
            picking.np_redelivery_url = (
                const.TRACKING_URL.format(number=picking.np_redelivery_number) if picking.np_redelivery_number else False)
            picking.np_linked_url = (
                const.TRACKING_URL.format(number=picking.np_linked_number) if picking.np_linked_number else False)

    @api.depends("np_linked_status_code", "np_state")
    def _compute_np_linked_arrived(self):
        for picking in self:
            picking.np_linked_arrived = (
                picking.np_linked_status_code in const.NP_LINKED_RECEIVED_CODES
                and picking.np_state in ("refused", "returning"))

    @api.depends("np_cost_on_site", "np_cod_fee")
    def _compute_np_cost_total(self):
        for picking in self:
            picking.np_cost_total = picking.np_cost_on_site + picking.np_cod_fee

    def _np_apply_status(self, code, text):
        """Store an NP status (StatusCode + text) on the waybill; return True if the state changed.

        The state comes from np.status.map by code. Unknown code: code and text are stored,
        the state is kept and the waybill stays in the scheduled update (warning in the log).
        """
        self.ensure_one()
        code = str(code or "").strip()
        mapping = self.env["np.status.map"].sudo().search([("code", "=", code)], limit=1) if code else False
        vals = {"np_status_code": code or False, "np_status_text": text or False,
                "np_status_date": fields.Datetime.now()}
        # "returned" is set by hand (the return transfer is done): later codes do not undo it
        manual = self.np_state == "returned"
        if mapping and not manual:
            vals.update(np_state=mapping.np_state, np_status_final=self._np_is_final(mapping, code))
        elif not mapping:
            _logger.warning("NP waybill %s: unknown StatusCode %r, add it to the NP status codes",
                            self.np_ttn_number, code)
        changed = bool(mapping) and not manual and mapping.np_state != self.np_state
        old_code = self.np_status_code
        if code and code != old_code:
            vals["np_status_changed"] = fields.Datetime.now()
        self.write(vals)
        self.np_cod_state = self._np_cod_state_now()
        if changed and self.np_state in const.NP_ATTENTION_STATES:
            self._np_schedule_activity(self._np_attention_summary())
        if changed or (code and code != old_code):
            # The cron runs as OdooBot (English): write the note in the language of the responsible user
            self.message_post(body=self.with_context(lang=self._np_message_lang()).env._(
                "Nova Poshta status of waybill %(number)s: %(text)s (code %(code)s).",
                number=self.np_ttn_number, text=text or "-", code=code or "-"))
        return changed

    def _np_cod_state_now(self):
        """Cash on delivery indicator from the stored code and state (no network).

        No cash on delivery in the order, or the waybill is cancelled: none. Code 11 (money paid
        out): transferred. Refused / returning / returned / destroyed: not received. Otherwise
        (including codes 9, 10 and 106): expected.
        """
        self.ensure_one()
        if not self._np_has_cod() or self.np_state == "cancelled":
            return "none"
        if self.np_status_code == const.NP_COD_DONE_CODE:
            return "transferred"
        if self.np_state in const.NP_COD_LOST_STATES:
            return "not_received"
        return "pending"

    def _np_is_final(self, mapping, code):
        """The 'final' flag of a status code; with cash on delivery a received parcel is final
        only when the money transfer is paid out (code 11)."""
        self.ensure_one()
        if mapping.is_final and mapping.np_state == "received" and self._np_has_cod():
            return code == const.NP_COD_DONE_CODE
        return mapping.is_final

    def _np_has_cod(self):
        """True if the waybill was sent with cash on delivery.

        From the stored waybill data (what NP has), so changing the order later does not change
        it. Waybills without stored data (created before 19.0.1.17.0): from the order, as before.
        """
        self.ensure_one()
        payload = self._np_payload_dict()
        if payload:
            return np_utils.backward_item(payload, "Money") is not False
        return bool(self.sale_id.np_cod)

    def _np_poll_max_days(self):
        """Polling limit in days (ir.config_parameter, 0 = no limit); a wrong value gives the default."""
        value = self.env["ir.config_parameter"].sudo().get_param(
            const.POLL_MAX_DAYS_PARAM, str(const.POLL_MAX_DAYS_DEFAULT))
        try:
            return max(0, int(value))
        except (TypeError, ValueError):
            return const.POLL_MAX_DAYS_DEFAULT

    def _np_message_lang(self):
        """Language for notes written by the scheduled action.

        Responsible user of the transfer, else the company partner, else the database default.
        """
        self.ensure_one()
        lang = self.user_id.lang or self.company_id.partner_id.lang
        if not lang:
            lang = self.env["res.partner"].with_context(lang=False).default_get(["lang"]).get("lang")
        return lang or "en_US"

    def _np_label_name(self, key):
        carrier = self.carrier_id
        name = "%s-%s-%s.pdf" % (carrier._get_delivery_label_prefix(), self.np_ttn_number, carrier.np_label_format)
        return scrub_secret(name, key)

    def _np_tracking_domain(self):
        """Waybills the scheduled update checks: NP, with a number, not final, whose status code
        changed within the polling limit (parameter delivery_novaposhta_ua.poll_max_days)."""
        domain = [("carrier_id.delivery_type", "=", "novaposhta"), ("np_ttn_number", "!=", False),
                  ("state", "=", "done"), ("np_state", "!=", "returned"),
                  # own status not final, or a linked waybill still on its way
                  "|", ("np_status_final", "=", False),
                  "&", ("np_linked_number", "!=", False), ("np_linked_final", "=", False)]
        days = self._np_poll_max_days()
        if days:
            cutoff = fields.Datetime.now() - timedelta(days=days)
            # no date (should not happen after the migration): the creation date counts
            domain += ["|", ("np_status_changed", ">=", cutoff),
                       "&", ("np_status_changed", "=", False), ("create_date", ">=", cutoff)]
        return domain

    def _np_tracking_phone(self):
        """Phone for getStatusDocuments (gives full status data); empty if unknown or invalid."""
        # the phone of the stored waybill data first: editing the waybill may have changed it
        phone = (self._np_payload_dict().get("RecipientsPhone") or self.sale_id.np_recipient_phone
                 or self.carrier_id.np_sender_phone)
        return np_utils.normalize_phone(phone)[1:] if np_utils.normalize_phone(phone) else ""

    @api.model
    def _np_cron_update_status(self):
        """Scheduled action 'Nova Poshta: update waybill statuses'."""
        self._np_update_status(commit=True)

    @api.model
    def _np_update_status(self, commit=False):
        """Ask NP for the statuses of active waybills, in batches per delivery method.

        Final waybills are not asked. A network/NP error of one batch is logged and the next
        batches go on; running it again just asks again (idempotent). With commit=True every
        batch is committed (scheduled action), so a later failure does not lose earlier ones.
        Returns the number of waybills whose state changed.
        """
        # by the last try: a waybill that failed goes to the end of the queue and cannot hold the others
        pickings = self.sudo().search(self._np_tracking_domain(),
                                      order="np_status_attempt asc nulls first, np_status_date asc, id asc")
        cron = self.env["ir.cron"]
        changed = 0
        remaining = len(pickings)
        for carrier in pickings.carrier_id:
            todo = pickings.filtered(lambda p: p.carrier_id == carrier)
            for batch in todo._np_split_batches():
                changed += batch._np_update_status_batch(carrier)
                remaining -= len(batch)
                if commit and not cron._commit_progress(len(batch), remaining=remaining):
                    return changed   # time budget of the cron run is over; next run continues
        return changed

    def _np_linked_to_poll(self):
        """True if the linked waybill is asked together with this one (own number, not final)."""
        self.ensure_one()
        return bool(self.np_linked_number and self.np_linked_number != self.np_ttn_number
                    and not self.np_linked_final)

    def _np_split_batches(self):
        """Pickings in groups whose documents (own + linked) fit one request (TRACKING_BATCH)."""
        batches, current, size = [], self.browse(), 0
        for picking in self:
            docs = 2 if picking._np_linked_to_poll() else 1
            if current and size + docs > const.TRACKING_BATCH:
                batches.append(current)
                current, size = self.browse(), 0
            current |= picking
            size += docs
        if current:
            batches.append(current)
        return batches

    def _np_update_status_batch(self, carrier):
        """One request for these waybills, then each answer in its own savepoint: a waybill whose answer
        cannot be stored keeps its error (np_status_error, WARNING in the log) and the others go on. The time
        of the try is stored first, so the next run starts with the other waybills."""
        self.write({"np_status_attempt": fields.Datetime.now()})
        try:
            rows = self._np_fetch_status_rows(carrier)
        except UserError as e:
            _logger.warning("NP status update of %s waybills (delivery method %s) failed: %s",
                            len(self), carrier.id, e.args[0])
            self.write({"np_status_error": self._np_error_text(e.args[0])})
            return 0
        changed = 0
        for picking in self:
            row = picking._np_pick_status_row(rows)
            if row is None:
                _logger.warning("NP status update: no answer for waybill %s", picking.np_ttn_number)
                picking.np_status_error = self._np_error_text(self.env._("Nova Poshta returned no status"))
                continue
            try:
                with self.env.cr.savepoint():
                    changed += picking._np_apply_status_row(row)
                    picking._np_process_linked(rows)
            except Exception as e:   # noqa: BLE001 - one waybill never stops the update of the others
                _logger.warning("NP status update: the answer for waybill %s was not stored", picking.np_ttn_number,
                                exc_info=True)
                picking.np_status_error = self._np_error_text(
                    e.args[0] if isinstance(e, UserError) else type(e).__name__)
                continue
            if picking.np_status_error:
                picking.np_status_error = False
        return changed

    @api.model
    def _np_error_text(self, reason):
        """The text of np_status_error: the reason (shortened) and when."""
        return self.env._("Status update failed: %s", str(reason or "")[:200])

    def _np_fetch_status_rows(self, carrier, linked=True):
        """getStatusDocuments for these transfers (one request); NP errors are raised as UserError.

        Linked waybills go into the same request. If NP rejects the request that has them, the
        own waybills are asked again without them (WARNING in the log): a linked waybill never
        breaks the update of the main one.
        """
        client = self.env["np.api.client"]
        documents = [{"DocumentNumber": p.np_ttn_number, "Phone": p._np_tracking_phone()} for p in self]
        extra = []
        if linked:
            extra = [{"DocumentNumber": p.np_linked_number, "Phone": p._np_linked_phone()}
                     for p in self if p._np_linked_to_poll()]
        try:
            return client.call(carrier, "TrackingDocument", "getStatusDocuments", {"Documents": documents + extra})
        except UserError as e:
            if not extra:
                raise
            _logger.warning("NP status request with %s linked waybills failed (%s); asking the main "
                            "waybills only", len(extra), e.args[0])
            return client.call(carrier, "TrackingDocument", "getStatusDocuments", {"Documents": documents})

    def _np_linked_phone(self):
        """Phone for the linked waybill: the sender's (NOT verified: the linked waybill may go the
        other way, see development notes). Empty if unknown or invalid."""
        phone = np_utils.normalize_phone(self.carrier_id.np_sender_phone)
        return phone[1:] if phone else ""

    def _np_pick_status_row(self, rows):
        """The answer row of this transfer (None if NP did not answer for it)."""
        self.ensure_one()
        by_number = {str(row.get("Number") or "").strip(): row for row in rows if isinstance(row, dict)}
        row = by_number.get(self.np_ttn_number)
        if row is None and len(rows) == 1 and isinstance(rows[0], dict) and not rows[0].get("Number"):
            row = rows[0]   # single document, answer without a number
        return row

    def _np_apply_status_row(self, row):
        """Store status and expected date of an answer row; return True if the state changed."""
        self.ensure_one()
        changed = self._np_apply_status(row.get("StatusCode"), row.get("Status"))
        if np_utils.np_flag_is_false(row.get("Edit")) and not self.np_edit_blocked:
            self.np_edit_blocked = True   # sticky: Edit = true later does not clear it
        self._np_store_money_transfer(row)
        self._np_store_linked_numbers(row)
        if self.np_state == "cancelled":   # NP deleted the waybill itself
            dropped = self.np_scheduled_delivery
            self.write({"np_estimated_date": False, "np_scheduled_delivery": False})
            self._np_sync_order_date(dropped=dropped)
        else:
            self._np_store_delivery_date(row)
            self._np_sync_order_date()
        return changed

    @api.depends("np_estimated_date", "np_scheduled_delivery")
    def _compute_np_delivery_expected(self):
        for picking in self:
            picking.np_delivery_expected = np_utils.format_np_delivery(
                picking.np_scheduled_delivery, picking.np_estimated_date)

    def _np_store_delivery_date(self, row):
        """ScheduledDeliveryDate of an answer row; an empty value does not erase."""
        self.ensure_one()
        text = row.get("ScheduledDeliveryDate")
        date = np_utils.parse_np_date(text)
        if not date:
            return
        moment = np_utils.parse_np_datetime(text)
        vals = {}
        if date != self.np_estimated_date:
            vals.update(np_estimated_date=date, np_scheduled_delivery=moment)
        elif moment and moment != self.np_scheduled_delivery:
            vals["np_scheduled_delivery"] = moment
        if vals:
            self.write(vals)

    def _np_sync_order_date(self, dropped=None):
        """Pass the NP delivery time to the order (sale.order._np_sync_commitment_date). Never raises:
        the waybill and its status matter more than the date of the order."""
        self.ensure_one()
        order = self.sale_id.sudo()
        if not order or self.picking_type_code == "incoming":
            return
        try:
            with self.env.cr.savepoint():
                order._np_sync_commitment_date(dropped)
        except Exception:   # noqa: BLE001
            _logger.warning("NP delivery date was not written to order %s", order.id, exc_info=True)

    def _np_store_linked_numbers(self, row):
        """Keep RedeliveryNum / LastCreatedOnTheBasisNumber / ...DocumentType; an empty value does
        not erase. A note in the chatter the first time a number appears or changes."""
        self.ensure_one()
        values = {
            "np_redelivery_number": str(row.get("RedeliveryNum") or "").strip(),
            "np_linked_number": str(row.get("LastCreatedOnTheBasisNumber") or "").strip(),
            "np_linked_type": str(row.get("LastCreatedOnTheBasisDocumentType") or "").strip(),
        }
        vals = {name: value for name, value in values.items() if value and value != self[name]}
        if not vals:
            return
        numbers_changed = [n for n in ("np_redelivery_number", "np_linked_number") if n in vals]
        if "np_linked_number" in vals:   # a new linked waybill: its status starts over
            vals.update(np_linked_status_code=False, np_linked_status_text=False, np_linked_final=False)
        self.write(vals)
        if numbers_changed:
            shown = ", ".join(dict.fromkeys(self[n] for n in ("np_redelivery_number", "np_linked_number") if self[n]))
            self.message_post(body=self.with_context(lang=self._np_message_lang()).env._(
                "Linked waybill: %(numbers)s.", numbers=shown))

    def _np_process_linked(self, rows):
        """Apply the answer for the linked waybill. Never raises: a missing row or a bad row is a
        WARNING in the log, the main waybill is already done."""
        self.ensure_one()
        if not self._np_linked_to_poll():
            return
        number = self.np_linked_number
        by_number = {str(r.get("Number") or "").strip(): r for r in rows if isinstance(r, dict)}
        row = by_number.get(number)
        if row is None:
            _logger.warning("NP status update: no answer for linked waybill %s of %s", number, self.np_ttn_number)
            return
        try:
            with self.env.cr.savepoint():
                self._np_apply_linked_row(row)
        except Exception:   # noqa: BLE001 - never break the update of the main waybill
            _logger.warning("NP status update: cannot store linked waybill %s of %s", number,
                            self.np_ttn_number, exc_info=True)

    def _np_apply_linked_row(self, row):
        """Store code, text and final flag of the linked waybill; a note and (once) an activity."""
        self.ensure_one()
        code = str(row.get("StatusCode") or "").strip()
        if not code:
            _logger.warning("NP status update: linked waybill %s of %s has no status code",
                            self.np_linked_number, self.np_ttn_number)
            return
        text = str(row.get("Status") or "").strip()
        mapping = self.env["np.status.map"].sudo().search([("code", "=", code)], limit=1)
        old_code = self.np_linked_status_code
        vals = {"np_linked_status_code": code, "np_linked_status_text": text or False}
        if mapping:
            vals["np_linked_final"] = mapping.is_final
        if code != old_code:
            vals["np_status_changed"] = fields.Datetime.now()
        self.write(vals)
        if code == old_code:
            return
        env = self.with_context(lang=self._np_message_lang()).env
        self.message_post(body=env._(
            "Status of linked waybill %(number)s: %(text)s (code %(code)s).",
            number=self.np_linked_number, text=text or "-", code=code))
        if code in const.NP_LINKED_RECEIVED_CODES and old_code not in const.NP_LINKED_RECEIVED_CODES \
                and self.np_state in ("refused", "returning"):
            self._np_schedule_activity(env._("Linked waybill received: check whether the parcel reached the sender"))

    def _np_attention_summary(self):
        """Text of the to-do for the current state (language of the responsible user)."""
        self.ensure_one()
        env = self.with_context(lang=self._np_message_lang()).env
        return {
            "refused": env._("Nova Poshta: the parcel was refused"),
            "returning": env._("Nova Poshta: the parcel is on its way back"),
            "destroyed": env._("Nova Poshta: the parcel was destroyed, file a claim"),
        }[self.np_state]

    def _np_open_activities(self):
        atype = self.env.ref(const.ACTIVITY_TYPE_XMLID)
        return self.activity_ids.filtered(lambda a: a.activity_type_id == atype)

    def _np_schedule_activity(self, summary):
        """The one open to-do about this parcel (one topic, one activity, whatever its reason).

        If it is already open, only its text is updated (refused -> returning, or a linked waybill
        received): never a second one. Found by its activity type, not by the text.
        """
        self.ensure_one()
        opened = self._np_open_activities()
        if opened:
            if opened[0].summary != summary:
                opened[0].sudo().summary = summary
            return
        user = self.user_id or self.sale_id.user_id or self.create_uid
        self.activity_schedule(act_type_xmlid=const.ACTIVITY_TYPE_XMLID, summary=summary, user_id=user.id)

    def _np_close_activities(self):
        """Mark the open to-do about this parcel as done (history stays in the chatter)."""
        self.ensure_one()
        env = self.with_context(lang=self._np_message_lang()).env
        self._np_open_activities().sudo().action_feedback(feedback=env._("Goods returned"))

    def action_np_goods_returned(self):
        """Button 'Goods returned': open the standard return wizard of this transfer.

        Nothing is changed here, and the wizard does not return anything by itself: the state
        becomes 'returned' only when the return transfer is validated (_np_mark_returned).
        """
        self.ensure_one()
        if (self.carrier_id.delivery_type != "novaposhta" or self.state != "done"
                or self.picking_type_code != "outgoing" or self.np_state not in const.NP_RETURNABLE_STATES):
            raise UserError(_("The goods can be returned only for a delivered transfer whose parcel "
                              "is refused or on its way back."))
        action = self.env["ir.actions.act_window"]._for_xml_id("stock.act_stock_return_picking")
        action["context"] = {"active_id": self.id, "active_ids": self.ids, "active_model": "stock.picking"}
        return action

    def _action_done(self):
        res = super()._action_done()
        self._np_mark_returned()
        return res

    def _np_mark_returned(self):
        """A return transfer (stock.return.picking sets return_id) is done: its Nova Poshta original
        in state refused / returning becomes 'returned'. Any done return counts, however it was created."""
        for picking in self.filtered(lambda p: p.state == "done" and p.return_id):
            original = picking.return_id.sudo()
            if original.carrier_id.delivery_type == "novaposhta" and original.np_state in const.NP_RETURNABLE_STATES:
                original._np_set_returned(picking)

    def _np_set_returned(self, return_picking):
        self.ensure_one()
        self.write({"np_state": "returned", "np_status_final": True, "np_status_changed": fields.Datetime.now()})
        self.np_cod_state = self._np_cod_state_now()
        self._np_close_activities()
        self.message_post(body=self.with_context(lang=self._np_message_lang()).env._(
            "Goods returned: transfer %(name)s is done. The Nova Poshta status of this waybill is no longer updated.",
            name=return_picking.name))

    def _np_store_money_transfer(self, row):
        """Keep LastTransactionStatusGM / LastAmountTransferGM as sent; an empty value does not erase."""
        self.ensure_one()
        vals = {}
        gm_status = str(row.get("LastTransactionStatusGM") or "").strip()
        if gm_status:
            vals["np_cod_gm_status"] = gm_status
        try:
            amount = float(str(row.get("LastAmountTransferGM") or "").replace(",", ".").strip() or 0)
        except ValueError:
            amount = 0.0
        if amount:
            vals["np_cod_gm_amount"] = amount
        if vals:
            self.write(vals)

    def action_np_refresh_status(self):
        """Button 'Update status': ask NP about this waybill now (same code as the scheduled action)."""
        self.ensure_one()
        if self.carrier_id.delivery_type != "novaposhta" or not self.np_ttn_number:
            raise UserError(_("This transfer has no Nova Poshta waybill."))
        picking = self.sudo()   # a warehouse user has no write access to every field, keys stay hidden anyway
        rows = picking._np_fetch_status_rows(picking.carrier_id)
        row = picking._np_pick_status_row(rows)
        if row is None:
            raise UserError(_("Nova Poshta returned no status for waybill %s.", self.np_ttn_number))
        picking._np_apply_status_row(row)
        picking._np_process_linked(rows)
        picking.np_status_error = False
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "type": "success",
                "message": _("Status: %(text)s (code %(code)s)",
                             text=picking.np_status_text or "-", code=picking.np_status_code or "-"),
                "next": {"type": "ir.actions.client", "tag": "soft_reload"},
            },
        }

    def _np_refresh_before_cancel(self, carrier):
        """Ask NP for the current status (one request) so a stale status does not decide the cancel.

        If the request fails, nothing changes: the caller tries to delete and shows NP's error.
        """
        self.ensure_one()
        try:
            row = self.sudo()._np_pick_status_row(self.sudo()._np_fetch_status_rows(carrier, linked=False))
        except UserError as e:
            _logger.info("NP status before cancel of %s not updated: %s", self.np_ttn_number, e.args[0])
            return
        if row and row.get("StatusCode"):
            self.sudo()._np_apply_status_row(row)

    def _np_refresh_if_stale(self):
        """'Change waybill' opens: ask the status again when it is older than const.STATUS_FRESH_MINUTES
        (or was never asked). Returns True if a request was sent. A failed request is only logged."""
        self.ensure_one()
        limit = fields.Datetime.now() - timedelta(minutes=const.STATUS_FRESH_MINUTES)
        if self.np_status_date and self.np_status_date > limit:
            return False
        self._np_refresh_before_update(self.carrier_id)
        return True

    def _np_refresh_before_update(self, carrier):
        """One status request before InternetDocument.update: stores the status and Edit = false.

        Returns the text why update must not be sent (the waybill is no longer 'Created', or NP said it
        cannot be changed), else False. Only a hint: a failed request or an answer without Edit lets
        the update go, and the answer of NP to update decides.
        """
        self.ensure_one()
        picking = self.sudo()
        try:
            row = picking._np_pick_status_row(picking._np_fetch_status_rows(carrier, linked=False))
        except UserError as e:
            _logger.info("NP status before update of %s not read: %s", self.np_ttn_number, e.args[0])
            return False
        if not row:
            return False
        if row.get("StatusCode"):
            picking._np_apply_status_row(row)
        elif np_utils.np_flag_is_false(row.get("Edit")):
            picking.np_edit_blocked = True
        silent, hints = self._np_edit_problems()
        if not (silent or hints):
            return False
        return _("Nova Poshta does not allow changing waybill %(number)s now: %(reason)s\n\n"
                 "Nothing was sent to Nova Poshta; the data in Odoo is unchanged.",
                 number=self.np_ttn_number, reason=(hints + silent)[0])

    def _np_payload_dict(self):
        """The stored request of the waybill (see np_doc_payload) as a dict; {} if none."""
        self.ensure_one()
        try:
            data = json.loads(self.np_doc_payload or "")
        except ValueError:
            return {}
        return data if isinstance(data, dict) else {}

    def _np_doc_address_dict(self):
        """The stored address of the waybill (np_doc_address) as a dict ({} when there is none)."""
        self.ensure_one()
        try:
            data = json.loads(self.np_doc_address or "")
        except ValueError:
            data = None
        return data if isinstance(data, dict) else {}

    @api.model
    def _np_address_text(self, data):
        """'вул. Городоцька, h. 10, apt. 5, 3 поверх' of an address dict (see _np_address_data)."""
        data = data or {}
        return ", ".join(p for p in (
            data.get("street"), data.get("house") and _("h. %s", data["house"]),
            data.get("flat") and _("apt. %s", data["flat"]), data.get("note")) if p)

    def _np_place_text(self, payload):
        """Text of the place of a request: the branch, or the address (by its Ref: the stored address of
        this waybill or one given in the context `np_address_texts` {Ref: text})."""
        self.ensure_one()
        kind, branch = self._np_waybill_kind(payload)
        if kind != "address":
            return branch.display_name or payload.get("RecipientAddress")
        ref = payload.get("RecipientAddress")
        texts = self.env.context.get("np_address_texts") or {}
        if ref in texts:
            return texts[ref]
        stored = self._np_doc_address_dict()
        return self._np_address_text(stored) if stored.get("ref") == ref else ref

    @api.model
    def _np_cargo_details_key(self, details):
        """CargoDetails as {Ref: quantity} to compare (the order of the items does not matter)."""
        key = {}
        for item in details or []:
            if isinstance(item, dict) and item.get("CargoDescription"):
                ref = item["CargoDescription"]
                key[ref] = key.get(ref, 0) + int(np_utils.parse_cost(item.get("Amount")))
        return key

    def _np_cargo_details_text(self, details):
        """'R14: шина × 4, Диск легковий R 15-17 × 2' (the name of the directory, else the Ref)."""
        key = self._np_cargo_details_key(details)
        kinds = self.env["np.tires.wheels"].search([
            ("ref", "in", list(key)), ("prod_environment", "=", bool(self.carrier_id.prod_environment))])
        names = {kind.ref: kind.display_name for kind in kinds}
        return ", ".join("%s × %d" % (names.get(ref, ref), amount) for ref, amount in key.items())

    def _np_order_waybill_diff(self, source=None):
        """Where the sales order differs from the waybill as sent to NP (np_doc_payload).

        List of dicts {key, label, order, waybill, transferable}: `order`/`waybill` are texts to
        show, `transferable` is True when the edit window can send the order value to NP
        (InternetDocument.update). Empty without an order or stored data. The recipient's name
        is not compared: the stored data holds only its NP Ref. No network.
        `source`: record with the Nova Poshta fields to compare (the "Update shipping cost"
        window), by default the order.
        """
        self.ensure_one()
        order, payload = self.sale_id, self._np_payload_dict()
        if not order or not payload or self.carrier_id.delivery_type != "novaposhta":
            return []
        src = source if source is not None else order
        mine = self.carrier_id._np_order_waybill_values(order, src)
        rows = []

        def add(key, label, order_text, waybill_text, transferable=False):
            rows.append({"key": key, "label": label, "order": order_text or "—",
                         "waybill": waybill_text or "—", "transferable": transferable})

        if abs(np_utils.parse_cost(mine["Weight"]) - np_utils.parse_cost(payload.get("Weight"))) > 0.0005:
            add("weight", _("Weight"), _("%s kg", self._np_num(mine["Weight"], 3)),
                _("%s kg", self._np_num(payload.get("Weight"), 3)), True)
        if int(np_utils.parse_cost(mine["Cost"])) != int(np_utils.parse_cost(payload.get("Cost"))):
            add("cost", _("Declared value"), _("%s UAH", self._np_num(mine["Cost"], 0)),
                _("%s UAH", self._np_num(payload.get("Cost"), 0)), True)
        if np_utils.normalize_phone(mine["RecipientsPhone"]) != np_utils.normalize_phone(payload.get("RecipientsPhone")):
            add("recipient_phone", _("Recipient phone"), np_utils.normalize_phone(mine["RecipientsPhone"])
                or mine["RecipientsPhone"], np_utils.normalize_phone(payload.get("RecipientsPhone")), True)
        if mine["PayerType"] != payload.get("PayerType"):
            # a third person is not offered by the edit window (Odoo does not know its Ref)
            add("payer_type", _("Delivery payer"), self._np_label("np_payer_type", mine["PayerType"]),
                self._np_label("np_payer_type", payload.get("PayerType")), mine["PayerType"] != "ThirdPerson")

        waybill_kind, waybill_branch = self._np_waybill_kind(payload)
        waybill_address = waybill_kind == "address"
        order_kind = "address" if mine["address"] else ("postomat" if src._np_is_postomat() else "warehouse")
        if order_kind != waybill_kind:
            add("delivery_kind", _("Delivery type"), self._np_label("np_delivery_kind", order_kind),
                self._np_label("np_delivery_kind", waybill_kind))
        if mine["CityRecipient"] != (payload.get("CityRecipient") or ""):
            city = self._np_directory_record("np.city", payload.get("CityRecipient"))
            add("city", _("City"), src.np_city_id.display_name,
                city.display_name or payload.get("CityRecipient"))
        if not mine["address"] and not waybill_address and mine["RecipientAddress"] != payload.get("RecipientAddress"):
            add("warehouse", _("Branch / parcel locker"), src.np_warehouse_id.display_name,
                waybill_branch.display_name or payload.get("RecipientAddress"))
        if mine["address"] and waybill_address:
            stored = self._np_doc_address_dict()
            if not self.carrier_id._np_same_address(mine["address_data"], stored):
                # the window sends it: a new Address.save, then the update
                add("address", _("Address"), self._np_address_text(mine["address_data"]),
                    self._np_address_text(stored), True)
        waybill_cod = self._np_waybill_cod(payload)
        # cash on delivery: a later waybill of a partial shipment has none (the first one has it)
        mine_cod = mine["cod"] if not order._np_cod_picking(exclude=self) else False
        if (mine_cod or False) != (waybill_cod or False):
            add("cod", _("Cash on delivery"), _("%s UAH", self._np_num(mine_cod, 0)) if mine_cod else _("No"),
                _("%s UAH", self._np_num(waybill_cod, 0)) if waybill_cod else _("No"))
        # return of documents: a later waybill of a partial shipment has none (the first one has it)
        mine_docs = mine["return_docs"] if not order._np_return_docs_picking(exclude=self) else False
        waybill_docs = np_utils.backward_item(payload, "Documents")
        if (mine_docs or False) != (waybill_docs or False):
            add("return_docs", _("Return delivery of documents"), self._np_return_docs_text(mine_docs),
                self._np_return_docs_text(waybill_docs), True)
        if mine["CargoType"] != payload.get("CargoType"):
            add("cargo_type", _("Cargo type"), self._np_label("np_cargo_type", mine["CargoType"]),
                self._np_label("np_cargo_type", payload.get("CargoType")))
        # tires and wheels: the kinds and quantities (sent by update since 19.0.1.53.0)
        if self._np_cargo_details_key(mine["CargoDetails"]) != self._np_cargo_details_key(payload.get("CargoDetails")):
            add("cargo_details", _("Tires and wheels"), self._np_cargo_details_text(mine["CargoDetails"]),
                self._np_cargo_details_text(payload.get("CargoDetails")), True)
        # the sender point (sent by update since 19.0.1.53.0)
        if mine["SenderAddress"] and mine["SenderAddress"] != (payload.get("SenderAddress") or ""):
            add("sender", _("From"), self.carrier_id._np_sender_point({"SenderAddress": mine["SenderAddress"]}).display_name,
                self.carrier_id._np_sender_point(payload).display_name or payload.get("SenderAddress"), True)
        # all places (their number too), weights aside: the total weight is compared above
        waybill_seats = payload.get("OptionsSeat") or [{}]
        mine_seats = [{k: v for k, v in s.items() if k != "weight"} for s in mine["seats"]]
        sent_seats = [{k: v for k, v in (s or {}).items() if k != "weight"} for s in waybill_seats]
        if mine_seats != sent_seats:
            add("package", _("Box / volume"), self._np_seats_text(mine["seats"]), self._np_seats_text(waybill_seats))
        return rows

    def _np_return_docs_text(self, item):
        """'Yes, payer — Recipient: «Документи»' for a Documents element, 'No' without it."""
        if not item:
            return _("No")
        return _("Yes, payer — %(payer)s: «%(text)s»",
                 payer=self._np_label("np_return_docs_payer", item.get("PayerType")) or "—",
                 text=item.get(const.RETURN_DOCS_DESCRIPTION_KEY) or "")

    def _np_waybill_kind(self, payload):
        """(delivery kind of the sent waybill: address / postomat / warehouse, its cached branch).

        To an address: ServiceType ...Doors (RecipientAddress is then the Ref of the address)."""
        if str(payload.get("ServiceType") or "").endswith("Doors") or not payload.get("RecipientAddress"):
            return "address", self.env["np.warehouse"]
        branch = self._np_directory_record("np.warehouse", payload.get("RecipientAddress"))
        return ("postomat" if branch.kind == "postomat" else "warehouse"), branch

    def _np_waybill_cod(self, payload):
        """Cash on delivery amount text of the sent waybill, False without cash on delivery."""
        return np_utils.cod_amount(payload)

    def _np_waybill_summary(self):
        """[(label, text)] of what the waybill holds and the edit window cannot change (for reference)."""
        self.ensure_one()
        payload = self._np_payload_dict()
        if not payload:
            return []
        kind, branch = self._np_waybill_kind(payload)
        city = self._np_directory_record("np.city", payload.get("CityRecipient"))
        place = (_("Address") if kind == "address" else _("Branch / parcel locker"), self._np_place_text(payload))
        order = self.sale_id
        recipient = order._np_recipient_full_name()
        if order._np_is_org():
            org = order.np_recipient_org_name or _("Organization")
            recipient = "%s (%s) — %s" % (org, order.np_recipient_edrpou or "—", recipient or "—")
        cod = self._np_waybill_cod(payload)
        rows = [
            (_("Delivery type"), self._np_label("np_delivery_kind", kind)),
            (_("City"), city.display_name or payload.get("CityRecipient")),
            place,
            (_("Recipient (from the order)"), recipient),
            (_("Cash on delivery"), _("%s UAH", self._np_num(cod, 0)) if cod else _("No")),
            (_("Cargo type"), self._np_label("np_cargo_type", payload.get("CargoType"))),
            (_("Box / volume"), self._np_seats_text(payload.get("OptionsSeat") or [{}])),
        ]
        return [(label, text or "—") for label, text in rows]

    def _np_seats_text(self, seats, with_weight=False):
        """Text of all OptionsSeat places without weights: one place as _np_seat_text, several as
        'Place 1: …; Place 2: …'. with_weight: several places also show the weight of each place (a
        change of the waybill that moves weight between places keeps the total weight)."""
        texts = [self._np_seat_text({k: v for k, v in (seat or {}).items() if k != "weight"}) for seat in seats]
        if with_weight and len(texts) > 1:
            weighed = []
            for seat, text in zip(seats, texts):
                weight = (seat or {}).get("weight")
                if weight:
                    text = ", ".join(filter(None, [
                        self.env._("%s kg", np_utils.format_number(self.env, weight, 3)), text]))
                weighed.append(text)
            texts = weighed
        if len(texts) <= 1:
            return texts[0] if texts else ""
        parts = []
        for number, text in enumerate(texts, 1):
            parts.append(self.env._("Place %(number)s: %(text)s", number=number, text=text or "—"))
        return "; ".join(parts)

    def _np_seat_text(self, seat):
        """Short text of an OptionsSeat place without weight: '30×20×10 cm, 0.006 m³, NP packaging'."""
        parts = []
        dims = [seat.get(k) for k in ("volumetricLength", "volumetricWidth", "volumetricHeight")]
        if all(dims):
            parts.append(_("%s cm", "×".join(self._np_num(d, 2, strip=True) for d in dims)))
        if seat.get("volumetricVolume"):
            parts.append(_("%s m³", self._np_num(seat["volumetricVolume"], 6, strip=True)))
        if seat.get("packRef"):
            parts.append(_("NP packaging"))
        return ", ".join(parts)

    def _np_num(self, value, digits, strip=False):
        """A number from the waybill data as text of the user's language (decimal comma, grouping)."""
        return np_utils.format_number(self.env, value, digits, strip=strip)

    def _np_label(self, field_name, value):
        """Translated label of a value of a selection field of sale.order (the value if unknown)."""
        if not value:
            return ""
        field = self.env["sale.order"]._fields[field_name]
        return dict(field._description_selection(self.env)).get(value, value)

    def _np_directory_record(self, model, ref):
        """Cached NP directory record (city, branch) by Ref in the mode of the carrier; empty if unknown."""
        if not ref:
            return self.env[model]
        return self.env[model].sudo().search(
            [("ref", "=", ref), ("prod_environment", "=", bool(self.carrier_id.prod_environment))], limit=1)

    def _np_order_diff_text(self):
        """One line for the order: 'Delivery payer: in the order X, in the waybill Y; ...'; False if equal."""
        self.ensure_one()
        parts = [_("%(field)s: in the order %(order)s, in the waybill %(waybill)s",
                   field=row["label"], order=row["order"], waybill=row["waybill"])
                 for row in self._np_order_waybill_diff()]
        return "; ".join(parts) or False

    def _np_edit_problems(self):
        """Why this waybill cannot be changed now: (silent, hints).

        `silent`: nothing to tell (not Nova Poshta, no waybill): the buttons of the core stay.
        `hints`: the reasons of the mode 'View only' (mockup 38), the first one is shown in gray in the
        order, the transfer and the window: editing off, the status, the label printed (from Odoo, or
        NP said so: np_edit_blocked), no stored data. The order adds "several waybills" itself.
        Several places, cash on delivery, delivery to an address, 'Tires and wheels' (19.0.1.53.0) and
        the sender point (19.0.1.53.0) are changed.
        """
        self.ensure_one()
        carrier = self.carrier_id
        if carrier.delivery_type != "novaposhta" or not (self.np_ttn_number and self.np_ttn_ref):
            return [_("This transfer has no Nova Poshta waybill.")], []
        if not carrier.np_allow_edit:
            return [], [_("Editing waybills is off in the settings of the delivery method.")]
        if self.np_state != "created":
            return [], [_("Waybill status '%s': the parcel is already handed over, changes are not possible.",
                          self._np_state_label())]
        if self._np_label_printed() or self.np_edit_blocked:
            # NP answers "Document is already printed" to the update of a printed waybill; np_edit_blocked:
            # NP said so (Edit = false, or that answer) after a print in the Nova Poshta account
            return [], [_("The label is printed. Nova Poshta does not allow changing the waybill after printing.")]
        payload = self._np_payload_dict()
        missing = [k for k in const.UPDATE_REQUIRED if not payload.get(k)]
        if not payload or missing:
            # a waybill without a stored request (not made by this module) or with an incomplete one
            return [], [_("The waybill was not created by this module or has no stored data: it cannot be "
                          "changed here.")]
        return [], []

    def _np_state_label(self):
        """The NP status of the waybill as the user reads it (the status list, else the text of NP)."""
        self.ensure_one()
        labels = dict(self._fields["np_state"]._description_selection(self.env))
        return labels.get(self.np_state) or self.np_status_text or self.np_status_code or "—"

    def action_np_open_price_window(self):
        """Button 'Change waybill' of the transfer: the same window as in the sales order
        (its 'Update' sends the change of the waybill to Nova Poshta)."""
        self.ensure_one()
        order = self.sale_id
        if not order or not self.np_can_edit:
            raise UserError(self.np_edit_hint or _("This transfer has no sales order with one waybill."))
        return order.with_context(carrier_recompute=True).action_open_delivery_wizard()

    def _np_label_printed(self):
        """True if a label of the current waybill was printed from Odoo (attachment exists)."""
        self.ensure_one()
        if not self.np_ttn_number:
            return False
        prefix = "%s-%s-" % (self.carrier_id._get_delivery_label_prefix(), self.np_ttn_number)
        return bool(self.env["ir.attachment"].search_count([
            ("res_model", "=", "stock.picking"), ("res_id", "=", self.id), ("name", "=like", prefix + "%")]))

    def action_np_print_label(self):
        """Download the waybill label from NP (format of the delivery method), attach it, download it.

        Not done automatically: after printing NP does not allow editing the waybill.
        """
        attachment = self._np_label_attachment()
        return {
            "type": "ir.actions.act_url",
            "url": "/web/content/%s?download=true" % attachment.id,
            "target": "self",
        }

    def _np_label_attachment(self):
        """The label PDF of the waybill as an attachment of the transfer: downloaded from NP once (format
        of the delivery method), then reused. Used by the report 'Print Nova Poshta waybill' (menu
        Print) and by action_np_print_label."""
        self.ensure_one()
        if self.carrier_id.delivery_type != "novaposhta" or not self.np_ttn_number:
            raise UserError(_("This transfer has no Nova Poshta waybill."))
        client = self.env["np.api.client"]
        _url, key = client._get_endpoint(self.carrier_id)
        name = self._np_label_name(key)
        attachment = self.env["ir.attachment"].search([
            ("res_model", "=", "stock.picking"), ("res_id", "=", self.id), ("name", "=", name)], limit=1)
        if not attachment:
            content = client.download_label(self.carrier_id, self.np_ttn_number, self.carrier_id.np_label_format)
            attachment = self.env["ir.attachment"].create({
                "name": name, "raw": content, "mimetype": "application/pdf",
                "res_model": "stock.picking", "res_id": self.id,
            })
            self.message_post(
                body=scrub_secret(_("Nova Poshta label of waybill %s printed.", self.np_ttn_number), key),
                attachment_ids=attachment.ids)
        return attachment
