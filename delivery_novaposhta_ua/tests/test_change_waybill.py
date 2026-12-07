"""'Change waybill' (19.0.1.52.0): the button instead of 'Update shipping cost', the fresh status when
the window opens, the mode 'View only' and the clear text of a refusal of Nova Poshta. The API is mocked."""
import json
from datetime import timedelta
from unittest.mock import patch

from lxml import etree

from odoo import fields
from odoo.exceptions import UserError
from odoo.tests import tagged

from ..models import np_constants as const
from ..models.np_api_client import NpApiError, NpNetworkError
from .test_ttn import CALL
from .test_update import NUMBER, NpWindowCase, _echo_row, _FakeNp

PRINTED = "The label is printed. Nova Poshta does not allow changing the waybill after printing."


@tagged("post_install", "-at_install")
class TestNpChangeWaybillButton(NpWindowCase):
    """Buttons of the order (mockups 38-40) and of the transfer."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        arch = cls.env["sale.order"].get_view(cls.env.ref("sale.view_order_form").id)["arch"]
        cls.arch = etree.fromstring(arch)
        cls.below = cls.arch.xpath("//div[@name='so_button_below_order_lines']")[0]

    def test_core_update_buttons_hidden_with_a_waybill(self):
        core = [b for b in self.below.iter("button") if b.get("name") == "action_open_delivery_wizard"
                and b.get("string") == "Update shipping cost"]
        self.assertEqual(len(core), 2)
        for button in core:
            self.assertIn("or (np_has_waybill)", button.get("invisible"))

    def test_change_waybill_button_in_place(self):
        ours = [b for b in self.below.iter("button") if b.get("string") == "Change waybill"]
        self.assertEqual(len(ours), 1)
        self.assertEqual(ours[0].get("name"), "action_open_delivery_wizard")
        self.assertIn("carrier_recompute", ours[0].get("context"))
        self.assertNotIn("text-warning", ours[0].get("class") or "")   # same style, not yellow
        self.assertEqual(ours[0].get("invisible"), "not np_has_waybill or not np_can_edit_waybill")
        line = self.below.xpath(".//div[@name='np_view_only_line']")[0]
        self.assertEqual(line.get("invisible"), "not np_has_waybill or np_can_edit_waybill")
        self.assertTrue(line.xpath(".//i[contains(@class, 'fa-lock')]"))

    def test_flags_of_the_order(self):
        self.assertTrue(self.order.np_has_waybill)
        self.assertTrue(self.order.np_can_edit_waybill)
        order = self._order()
        self.assertFalse(order.np_has_waybill)   # no waybill: the core buttons as they are

    def test_transfer_button_renamed(self):
        arch = self.env["stock.picking"].get_view(
            self.env.ref("stock_delivery.view_picking_withcarrier_out_form").id)["arch"]
        button = etree.fromstring(arch).xpath("//button[@name='action_np_open_price_window']")[0]
        self.assertEqual(button.get("string"), "Change waybill")

    def test_allow_edit_on_by_default_for_new_methods(self):
        self.assertTrue(self.env["delivery.carrier"].default_get(["np_allow_edit"])["np_allow_edit"])


@tagged("post_install", "-at_install")
class TestNpChangeWaybillStatus(NpWindowCase):
    """The status is asked again when the window opens and is older than 5 minutes."""

    def _open(self, fake):
        with patch(CALL, side_effect=fake):
            return self.order.with_context(carrier_recompute=True).action_open_delivery_wizard()

    def test_title(self):
        self.picking.np_status_date = fields.Datetime.now()
        self.assertEqual(self._open(_FakeNp(self.old))["name"], "Change waybill")
        order = self._order()
        order.carrier_id = self.carrier
        action = order.with_context(carrier_recompute=True).action_open_delivery_wizard()
        self.assertEqual(action["name"], "Update shipping cost")   # no waybill: as the core

    def test_fresh_status_no_request(self):
        self.picking.np_status_date = fields.Datetime.now() - timedelta(minutes=const.STATUS_FRESH_MINUTES - 1)
        fake = _FakeNp(self.old)
        self._open(fake)
        self.assertEqual(fake.methods(), [])

    def test_stale_status_asked_again(self):
        self.picking.np_status_date = fields.Datetime.now() - timedelta(minutes=const.STATUS_FRESH_MINUTES + 1)
        fake = _FakeNp(self.old)
        self._open(fake)
        self.assertEqual(fake.methods(), ["getStatusDocuments"])
        self.assertGreater(self.picking.np_status_date, fields.Datetime.now() - timedelta(minutes=1))
        self.assertTrue(self.order.np_can_edit_waybill)

    def test_printed_in_np_account_turns_view_only(self):
        self.picking.np_status_date = False
        fake = _FakeNp(self.old, status=lambda sent, old: _echo_row(old, Edit=False))
        self._open(fake)
        self.assertTrue(self.picking.np_edit_blocked)
        self.assertFalse(self.order.np_can_edit_waybill)
        self.assertEqual(self.order.np_edit_waybill_hint, PRINTED)
        wiz = self._window()
        self.assertTrue(wiz.np_view_only)
        self.assertEqual((wiz.np_waybill_status, wiz.np_waybill_status_text), ("locked", PRINTED))

    def test_handed_over_turns_view_only(self):
        self.picking.np_status_date = False
        fake = _FakeNp(self.old, status=lambda sent, old: _echo_row(old, StatusCode="5", Status="In transit"))
        self._open(fake)
        self.assertEqual(self.picking.np_state, "in_transit")
        self.assertIn("the parcel is already handed over", self.order.np_edit_waybill_hint)

    def test_network_error_does_not_stop_the_window(self):
        self.picking.np_status_date = False
        action = self._open(_FakeNp(self.old, status=NpNetworkError("timeout")))
        self.assertEqual(action["res_model"], "choose.delivery.carrier")
        self.assertTrue(self.order.np_can_edit_waybill)   # the last known status counts

    def test_not_editable_no_request(self):
        self.carrier.np_allow_edit = False
        self.picking.np_status_date = False
        fake = _FakeNp(self.old)
        self._open(fake)
        self.assertEqual(fake.methods(), [])


@tagged("post_install", "-at_install")
class TestNpChangeWaybillViewOnly(NpWindowCase):
    """Mode 'View only' of the window (mockup 37)."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        arch = cls.env["choose.delivery.carrier"].get_view(
            cls.env.ref("delivery.choose_delivery_carrier_view_form").id)["arch"]
        cls.arch = etree.fromstring(arch)

    def test_every_field_read_only_in_view_mode(self):
        fields = self.env["choose.delivery.carrier"]._fields
        for node in self.arch.iter("field"):
            if any(p.tag == "field" for p in node.iterancestors()):
                continue
            if node.get("invisible") in ("1", "True") or node.get("readonly") in ("1", "True"):
                continue
            if fields[node.get("name")].readonly:
                # read only in the model (hints, status lines): stays read only in every mode
                self.assertNotIn("np_view_only", node.get("readonly") or "", node.get("name"))
                continue
            self.assertIn("np_view_only", node.get("readonly") or "", node.get("name"))

    def test_hints_are_text_in_every_mode(self):
        """19.0.1.53.0: a Char hint (np_recipient_pays_note, np_volumetric_hint, ...) was an input cut to one
        line: every hint of the zone 'Hints' and the lines at the top are read only, in every mode."""
        fields = self.env["choose.delivery.carrier"]._fields
        zone = self.arch.xpath("//div[@name='np_hints']")[0]
        names = {f.get("name") for f in zone.iter("field")} | {"np_waybill_status_text", "np_update_error"}
        self.assertIn("np_recipient_pays_note", names)
        self.assertIn("np_volumetric_hint", names)
        for node in self.arch.iter("field"):
            if node.get("name") in names:
                # read only in the model (no attribute), or written by the window and read only here
                if fields[node.get("name")].readonly:
                    self.assertIsNone(node.get("readonly"), node.get("name"))
                else:
                    self.assertEqual((node.get("readonly"), node.get("force_save")), ("1", "1"), node.get("name"))

    def test_buttons_hidden_but_close(self):
        footer = self.arch.xpath("//footer")[0]
        for button in footer.iter("button"):
            if button.get("special") == "cancel":
                continue
            self.assertTrue(button.get("invisible").startswith("np_view_only or"), button.get("string"))
        cancel = footer.xpath("./button[@special='cancel']")
        self.assertEqual([(b.get("string"), b.get("invisible")) for b in cancel],
                         [("Discard", "np_view_only"), ("Close", "not np_view_only")])
        rate = self.arch.xpath("//button[@name='update_price']")
        self.assertTrue(rate and all(b.get("invisible").startswith("np_view_only") for b in rate))

    def test_columns_of_inner_lists_untouched(self):
        seats = self.arch.xpath("//field[@name='np_seat_ids']")[0]
        self.assertIn("np_view_only", seats.get("readonly"))
        for column in seats.iter("field"):
            if column is not seats:
                self.assertNotIn("np_view_only", column.get("readonly") or "")

    def test_reason_line_with_lock(self):
        line = self.arch.xpath("//div[@name='np_view_only_reason']")[0]
        self.assertEqual(line.get("invisible"), "np_waybill_status != 'locked'")
        self.assertTrue(line.xpath(".//i[contains(@class, 'fa-lock')]"))

    def test_editable_window_is_not_view_only(self):
        wiz = self._window()
        self.assertFalse(wiz.np_view_only)
        self.assertEqual(wiz.np_waybill_status, "same")

    def test_no_snapshot_reason(self):
        self.picking.np_doc_payload = False
        wiz = self._window()
        self.assertTrue(wiz.np_view_only)
        self.assertEqual(wiz.np_waybill_status_text,
                         "The waybill was not created by this module or has no stored data: it cannot be "
                         "changed here.")


@tagged("post_install", "-at_install")
class TestNpChangeWaybillRefusal(NpWindowCase):
    """A refusal of InternetDocument.update: a clear text by errorCodes, the answer of NP with its codes,
    the chatter of the transfer (Nova Poshta API docs)."""

    def _refuse(self, codes, text):
        fake = _FakeNp(self.old, update=NpApiError(
            "Nova Poshta error (InternetDocument.update): %s" % text, codes, np_text=text))
        wiz, result, _f = self._update(fake, np_total_weight=2)
        return self._reopened(wiz, result)

    def test_unknown_code(self):
        error = self._refuse(["99999999999"], "Something else")
        self.assertIn("Nova Poshta did not change waybill %s: Nova Poshta refused the change." % NUMBER, error)
        self.assertIn("Nova Poshta answer: Something else (codes 99999999999)", error)
        self.assertIn("The waybill in Nova Poshta and the data in Odoo are unchanged.", error)
        self.assertFalse(self.picking.np_edit_blocked)
        self.assertIn("99999999999", " ".join(self.picking.message_ids.mapped("body")))
        self.assertEqual(json.loads(self.picking.np_doc_payload), self.old)

    def test_parcel_in_locker_blocks(self):
        error = self._refuse(["20000203941"], "Parcel is in Postomat. Update denied")
        self.assertIn("The parcel is already in the parcel locker", error)
        self.assertTrue(self.picking.np_edit_blocked)
        self.assertFalse(self.order.np_can_edit_waybill)

    def test_known_code_not_blocking(self):
        error = self._refuse(["20000203726"], "Recipient Warehouse Max Cost exceeded: 10000")
        self.assertIn("The declared value is too high for the recipient branch.", error)
        self.assertIn("(codes 20000203726)", error)
        self.assertFalse(self.picking.np_edit_blocked)
        self.assertTrue(self.order.np_can_edit_waybill)   # the user may fix the value and try again

    def test_two_known_codes_one_text_each(self):
        error = self._refuse(["20000201069", "20000200205"], "Update fail - document not found.; not found")
        self.assertEqual(error.count("Nova Poshta did not find the waybill."), 1)

    def test_every_blocking_code_has_a_text(self):
        for code in const.UPDATE_BLOCKING_CODES:
            self.assertIn(code, const.UPDATE_ERROR_CODES)

    def test_check_before_sending_not_in_chatter(self):
        """Local checks (nothing sent) are not refusals of NP: no chatter note."""
        before = len(self.picking.message_ids)
        with self.assertRaises(UserError):
            self._update(np_declared_value=100, np_cod=True, np_cod_amount=700)
        self.assertEqual(len(self.picking.message_ids), before)
