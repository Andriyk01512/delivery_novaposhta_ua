from datetime import date, datetime
from unittest.mock import patch

from odoo.tests import new_test_user, tagged

from ..models import np_utils
from .test_status import NpStatusCase
from .test_ttn import CALL

NUMBER = "20450000000001"
LOGGER = "odoo.addons.delivery_novaposhta_ua.models.stock_picking"


@tagged("post_install", "-at_install")
class TestNpDeliveryDate(NpStatusCase):
    """Planned delivery time of NP: shown on the order, optionally written to commitment_date."""

    def setUp(self):
        super().setUp()
        self.order = self.picking.sale_id
        self.carrier.np_write_commitment_date = True

    def _status(self, when, code="901", picking=None, number=NUMBER):
        picking = picking or self.picking
        row = {"Number": number, "StatusCode": code, "Status": "x", "ScheduledDeliveryDate": when}
        with patch(CALL, return_value=[row]):
            picking.action_np_refresh_status()

    def _second_waybill(self):
        """A second done transfer of the order with its own waybill."""
        picking = self.picking.copy()
        picking.write({"sale_id": self.order.id, "carrier_id": self.carrier.id,
                       "np_ttn_number": "20450000000002", "np_ttn_ref": "doc-2", "np_state": "created"})
        return picking

    def _cancel(self, picking):
        with patch(CALL, side_effect=lambda c, model, method, props=None:
                   [] if method == "getStatusDocuments" else [{"Ref": "doc"}]):
            picking.cancel_shipment()

    def test_parse_and_time_zone(self):
        for text in ("20-11-2026 18:00:00", "20.11.2026 18:00:00", "2026-11-20 18:00:00"):
            self.assertEqual(np_utils.parse_np_date(text), date(2026, 11, 20), text)
            self.assertEqual(np_utils.parse_np_datetime(text), datetime(2026, 11, 20, 16), text)
        self.assertEqual(np_utils.parse_np_datetime("20-07-2026 18:00:00"), datetime(2026, 7, 20, 15))
        self.assertEqual(np_utils.parse_np_date("21.11.2026"), date(2026, 11, 21))
        for text in ("", None, "21.11.2026", "скоро", "01-01-0001 00:00:00"):
            self.assertFalse(np_utils.parse_np_datetime(text), text)

    def test_shown_in_kyiv_time(self):
        self.assertEqual(self.order.np_delivery_expected, "21.11.2026")   # the waybill: a day only
        self.assertFalse(self.order.commitment_date)
        self.env.user.tz = "America/New_York"
        self._status("22-11-2026 18:30:00")
        self.assertEqual(self.picking.np_scheduled_delivery, datetime(2026, 11, 22, 16, 30))
        self.assertEqual(self.picking.np_delivery_expected, "22.11.2026 18:30")
        self.assertEqual(self.order.np_delivery_expected, "22.11.2026 18:30")
        self._status("")   # an empty value does not erase
        self.assertEqual(self.order.np_delivery_expected, "22.11.2026 18:30")

    def test_written_without_moving_deadlines_or_notes(self):
        line = self.order.order_line.filtered(lambda l: not l.is_delivery)[:1]
        move = line.move_ids[:1].copy({"picking_id": False, "picked": False})   # a move still to do
        move.write({"sale_line_id": line.id, "location_final_id": self.order.partner_shipping_id
                    .property_stock_customer.id})
        move.write({"date_deadline": datetime(2026, 11, 1, 10)})
        self.assertNotIn(move.state, ("done", "cancel"))
        planned = move.date
        messages = len(self.order.message_ids)
        self._status("22-11-2026 18:00:00")
        self.assertEqual(self.order.commitment_date, datetime(2026, 11, 22, 16))
        self.assertEqual(self.order.np_commitment_date, datetime(2026, 11, 22, 16))
        self.assertEqual((move.date_deadline, move.date), (datetime(2026, 11, 1, 10), planned))
        self.env.flush_all()
        self.assertEqual(len(self.order.message_ids), messages)
        self._status("23-11-2026 12:00:00")   # NP moved it: our date follows
        self.assertEqual(self.order.commitment_date, datetime(2026, 11, 23, 10))
        # typed by hand: the core moves the deadlines as always
        self.order.commitment_date = datetime(2026, 12, 1, 10)
        self.assertEqual(move.date_deadline, datetime(2026, 12, 1, 10))

    def test_option_off(self):
        self.carrier.np_write_commitment_date = False
        self._status("22-11-2026 18:00:00")
        self.assertFalse(self.order.commitment_date)
        self.assertEqual(self.order.np_delivery_expected, "22.11.2026 18:00")
        self.assertFalse(self.env["delivery.carrier"].default_get(["np_write_commitment_date"])
                         .get("np_write_commitment_date"))

    def test_manual_date_kept_and_erased_stays_erased(self):
        manual = datetime(2026, 12, 1, 10)
        self.order.commitment_date = manual
        self._status("22-11-2026 18:00:00", code="1")
        self.assertEqual(self.order.commitment_date, manual)
        self._cancel(self.picking)
        self.assertEqual(self.order.commitment_date, manual)

    def test_erased_by_manager(self):
        self._status("22-11-2026 18:00:00")
        self.order.commitment_date = False
        self._status("22-11-2026 18:00:00")
        self.assertFalse(self.order.commitment_date)
        self._status("23-11-2026 18:00:00")
        self.assertEqual(self.order.commitment_date, datetime(2026, 11, 23, 16))

    def test_latest_of_two_waybills_and_cancel(self):
        second = self._second_waybill()
        self._status("25-11-2026 12:00:00", code="1", picking=second, number=second.np_ttn_number)
        self._status("22-11-2026 18:00:00", code="1")
        self.assertEqual(self.order.commitment_date, datetime(2026, 11, 25, 10))
        self.assertEqual(self.order.np_delivery_expected, "25.11.2026 12:00 (waybill 20450000000002)")
        self._cancel(second)
        self.assertFalse(second.np_estimated_date or second.np_scheduled_delivery)
        self.assertEqual(self.order.commitment_date, datetime(2026, 11, 22, 16))
        self.assertEqual(self.order.np_delivery_expected, "22.11.2026 18:00")
        self.carrier.np_write_commitment_date = False   # our date is removed even then
        self._cancel(self.picking)
        self.assertFalse(self.order.commitment_date or self.order.np_commitment_date)
        self.assertFalse(self.order.np_delivery_expected)
        self.assertFalse(self.picking.np_estimated_date or self.picking.np_scheduled_delivery)

    def test_deleted_by_np(self):
        self._status("22-11-2026 18:00:00")
        self.picking._np_apply_status_row({"StatusCode": "2", "Status": "Видалено"})
        self.assertEqual(self.picking.np_state, "cancelled")
        self.assertFalse(self.order.commitment_date or self.picking.np_scheduled_delivery)

    def test_frozen_when_received_or_refused(self):
        self._status("22-11-2026 18:00:00")
        kept = datetime(2026, 11, 22, 16)
        self._status("26-11-2026 10:00:00", code="909")
        self.assertEqual(self.picking.np_state, "received")
        self.assertEqual(self.order.commitment_date, kept)
        self.picking.np_state = "refused"
        self.picking.np_scheduled_delivery = datetime(2026, 11, 28, 10)
        self.picking._np_sync_order_date()
        self.assertEqual(self.order.commitment_date, kept)

    def test_stock_user_without_sales_rights(self):
        user = new_test_user(self.env, login="np_stock_date", groups="stock.group_stock_user")
        self._status("22-11-2026 18:00:00", picking=self.picking.with_user(user))
        self.assertEqual(self.order.commitment_date, datetime(2026, 11, 22, 16))

    def test_failure_does_not_break_status(self):
        with patch.object(type(self.order), "_np_sync_commitment_date", side_effect=ValueError("boom")), \
                self.assertLogs(LOGGER, "WARNING"):
            self._status("22-11-2026 18:00:00")
        self.assertEqual(self.picking.np_state, "in_transit")
