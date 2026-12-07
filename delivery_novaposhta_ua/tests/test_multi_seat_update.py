"""A created waybill of several places changed from the 'Update shipping cost' window
(InternetDocument.update with OptionsSeat), the status check before 'Update' and the sticky
"NP does not allow changing" flag. The API is mocked."""
import json
from unittest.mock import MagicMock, patch

from odoo.exceptions import UserError
from odoo.tests import tagged

from ..models import np_constants as const
from ..models import np_utils
from .test_multi_seat import NpMultiSeatCase
from .test_ttn import CALL, _fake_np
from .test_update import NUMBER, NpWindowCase, _echo_row, _FakeNp


@tagged("post_install", "-at_install")
class TestNpMultiSeatUpdate(NpWindowCase, NpMultiSeatCase):

    def setUp(self):
        super().setUp()
        self.single = self.picking          # the waybill of one place of NpWindowCase
        self.picking = self._two_place_picking()
        self.order = self.picking.sale_id
        self.old = json.loads(self.picking.np_doc_payload)

    def _two_place_picking(self):
        order = self._confirmed_order()
        order.np_declared_value = 1000
        order.write(order._np_seat_write_vals([
            self._seat(self.own_s, (20, 15, 10), 0.4, contents={self.coaster: 3}),
            self._seat(self.np_m, (25, 20, 10), 1.1, kind="np", contents={self.vase: 1})]))
        picking = order.picking_ids
        with patch(CALL, side_effect=_fake_np()):
            self._validate(picking)
        return picking

    def _press(self, edit, fake=None, order=None):
        """Open the window, change the places with `edit(form)`, press 'Update'."""
        fake = fake or _FakeNp(self.old)
        with patch(CALL, side_effect=_FakeNp(self.old)):
            form = self._form(order)
            edit(form)
            wiz = form.save()
        with patch(CALL, side_effect=fake):
            result = wiz.button_confirm()
        return wiz, result, fake

    @staticmethod
    def _weigh(index, weight):
        def edit(form):
            with form.np_seat_ids.edit(index) as row:
                row.np_weight = weight
        return edit

    def _seat_weights(self, order=None):
        return (order or self.order).np_seat_ids.sorted("sequence").mapped("np_weight")

    # ---- what is editable ----
    def test_two_places_are_editable(self):
        self.assertEqual(json.loads(self.picking.np_doc_payload)["SeatsAmount"], "2")
        self.assertEqual(self.picking._np_edit_problems(), ([], []))
        self.assertTrue(self.picking.np_can_edit)
        self.assertFalse(self.order.np_edit_waybill_hint)
        with patch(CALL, side_effect=_FakeNp(self.old)):
            form = self._form()
        self.assertFalse(form.np_seats_locked)
        self.assertTrue(form.np_has_waybill)        # no automatic packing on a waybill
        self.assertEqual(len(form.np_seat_ids), 2)

    def test_label_printed_in_odoo_locks_the_places(self):
        prefix = "%s-%s-" % (self.carrier._get_delivery_label_prefix(), NUMBER)
        self.env["ir.attachment"].create({
            "name": prefix + "pdf_100x100.pdf", "raw": b"%PDF", "res_model": "stock.picking",
            "res_id": self.picking.id})
        with patch(CALL, side_effect=_FakeNp(self.old)):
            form = self._form()
        self.assertTrue(form.np_seats_locked)
        self.assertIn("The label is printed", self.order.np_edit_waybill_hint)

    def test_recalculate_button_only_while_the_waybill_can_be_changed(self):
        arch = self.env["choose.delivery.carrier"].get_views([(False, "form")])["views"]["form"]["arch"]
        self.assertRegex(
            arch, r'name="action_np_repack"[^>]*invisible="np_view_only or \(np_seats_locked or np_cargo_type != \'Parcel\'\)"')
        with patch(CALL, side_effect=_FakeNp(self.old)):
            self.assertFalse(self._form().np_seats_locked)      # editable: the button is shown
        self.picking.np_edit_blocked = True
        with patch(CALL, side_effect=_FakeNp(self.old)):
            wiz = self._form().save()
        self.assertTrue(wiz.np_seats_locked)                    # locked: hidden, and the method does nothing
        with patch.object(type(wiz), "_np_pack_values", side_effect=AssertionError("must not repack")):
            wiz.action_np_repack()

    def _goods_waybill(self):
        """A waybill of three manual places for an order of 3 coasters and a vase (packed separately):
        the automatic packing gives two other places."""
        order = self._order_of((self.coaster, 3), (self.vase, 1))
        order.write({
            "np_delivery_kind": "warehouse", "np_city_id": self.city.id, "np_warehouse_id": self.branch.id,
            "np_recipient_last_name": "Шевченко", "np_recipient_first_name": "Тарас",
            "np_recipient_phone": "0671234567", "np_declared_value": 1000})
        order.action_confirm()
        order.write(order._np_seat_write_vals([
            self._seat(self.own_l, (30, 20, 10), 0.5, manual=True) for _i in range(3)]))
        with patch(CALL, side_effect=_fake_np()):
            self._validate(order.picking_ids)
        return order

    def test_recalculate_changes_only_the_window_then_update_sends_it(self):
        order = self._goods_waybill()
        old = json.loads(order.picking_ids.np_doc_payload)
        self.assertEqual(old["SeatsAmount"], "3")
        with patch(CALL, side_effect=_FakeNp(old)):
            wiz = self._form(order).save()
        self.assertFalse(wiz.np_seats_locked)
        self.assertEqual(len(wiz.np_seat_ids), 3)            # opening shows the places of the waybill
        with self._only_boxes(), patch(CALL, side_effect=AssertionError("no request to Nova Poshta")):
            wiz.action_np_repack()
        seats = wiz.np_seat_ids.sorted("sequence")
        self.assertEqual(len(seats), 2)
        self.assertFalse(seats.filtered("np_is_manual"))
        self.assertEqual(order.np_seat_count, 3)             # nothing written to the order yet
        self.assertEqual(json.loads(order.picking_ids.np_doc_payload), old)
        fake = _FakeNp(old)
        with patch(CALL, side_effect=fake):
            result = wiz.button_confirm()
        self.assertEqual(result["params"]["type"], "success", result["params"]["message"])
        self.assertEqual(fake.methods(), ["getStatusDocuments", "update", "getStatusDocuments"])
        self.assertEqual((fake.sent["SeatsAmount"], len(fake.sent["OptionsSeat"])), ("2", 2))
        self.assertEqual([s["weight"] for s in fake.sent["OptionsSeat"]],
                         ["%.3f" % max(w, 0.1) for w in seats.mapped("np_weight")])
        self.assertEqual(order.np_seat_count, 2)

    # ---- the request and Odoo after it ----
    def test_update_sends_the_full_request_with_every_place(self):
        _w, result, fake = self._press(self._weigh(0, 0.9))
        self.assertEqual(result["params"]["type"], "success", result["params"]["message"])
        sent = fake.sent
        missing = [k for k in const.UPDATE_REQUIRED if not sent.get(k)]
        self.assertEqual(missing, [])
        self.assertEqual((sent["SeatsAmount"], sent["Weight"]), ("2", "2.000"))
        self.assertEqual([s["weight"] for s in sent["OptionsSeat"]], ["0.900", "1.100"])
        self.assertEqual(sent["OptionsSeat"][1]["packRef"], "pk-m")
        self.assertNotIn("VolumeGeneral", sent)
        self.assertEqual(fake.methods(), ["getStatusDocuments", "update", "getStatusDocuments"])
        # Odoo follows: the stored request, the price of NP, the places of the order
        self.assertEqual(json.loads(self.picking.np_doc_payload)["OptionsSeat"], sent["OptionsSeat"])
        self.assertEqual(self.picking.np_cost_on_site, 82.5)
        self.assertEqual(self._seat_weights(), [0.9, 1.1])
        self.assertAlmostEqual(self.order.np_total_weight, 2.0)
        self.assertTrue(self._line())
        # the chatter shows the weight of every place (the total alone would hide a move between places)
        note = self._note()
        self.assertIn("Place 1: 0.400 kg", note)
        self.assertIn("Place 1: 0.900 kg", note)

    def test_a_third_place_is_added(self):
        def add(form):
            with form.np_seat_ids.new() as row:
                row.np_length_cm, row.np_width_cm, row.np_height_cm = 10, 10, 10
                row.np_weight = 0.5
        _w, result, fake = self._press(add)
        self.assertEqual(result["params"]["type"], "success", result["params"]["message"])
        self.assertEqual((fake.sent["SeatsAmount"], len(fake.sent["OptionsSeat"]), fake.sent["Weight"]),
                         ("3", 3, "2.000"))
        self.assertEqual(self.order.np_seat_count, 3)

    def test_two_places_become_one(self):
        _w, result, fake = self._press(lambda form: form.np_seat_ids.remove(index=1))
        self.assertEqual(result["params"]["type"], "success", result["params"]["message"])
        self.assertEqual((fake.sent["SeatsAmount"], len(fake.sent["OptionsSeat"])), ("1", 1))
        self.assertFalse(self.order.np_seat_ids)     # one place lives in the fields of the order

    def test_one_place_becomes_two(self):
        self.old = json.loads(self.single.np_doc_payload)

        def add(form):
            with form.np_seat_ids.new() as row:
                row.np_length_cm, row.np_width_cm, row.np_height_cm = 10, 10, 10
                row.np_weight = 0.5
        _w, result, fake = self._press(add, order=self.single.sale_id)
        self.assertEqual(result["params"]["type"], "success", result["params"]["message"])
        self.assertEqual((fake.sent["SeatsAmount"], len(fake.sent["OptionsSeat"])), ("2", 2))
        self.assertEqual(self.single.sale_id.np_seat_count, 2)

    def test_parcel_locker_keeps_one_place(self):
        def to_locker(form):
            form.np_warehouse_id = self.locker
        fake = _FakeNp(self.old)
        with self.assertRaisesRegex(UserError, "parcel locker"):
            self._press(to_locker, fake)
        self.assertNotIn("update", fake.methods())
        self.assertEqual(self._seat_weights(), [0.4, 1.1])

    def test_refusal_keeps_the_places(self):
        fake = _FakeNp(self.old, update=UserError("Nova Poshta error (InternetDocument.update): Weight is wrong"))
        wiz, result, _f = self._press(self._weigh(0, 0.9), fake)
        self.assertIn("Weight is wrong", self._reopened(wiz, result))
        self.assertEqual(json.loads(self.picking.np_doc_payload), self.old)
        self.assertEqual(self._seat_weights(), [0.4, 1.1])
        self.assertFalse(self.picking.np_edit_blocked)

    def test_np_warnings_with_success_are_not_errors(self):
        from ..models.np_api_client import post_np
        answer = MagicMock(status_code=200, history=[])
        answer.json.return_value = {
            "success": True, "data": [{"Ref": "doc-1", "CostOnSite": "300"}], "errors": [],
            "warnings": ["Weight is changed", "VolumeWeight is changed", "VolumeGeneral is changed"],
            "warningCodes": ["30000200881", "30000200888", "30000200889"]}
        with patch("requests.post", return_value=answer):
            data = post_np("http://x", "k", "InternetDocument", "update", {})
        self.assertEqual(data[0]["CostOnSite"], "300")

    # ---- the status before 'Update' and the sticky flag ----
    def test_edit_false_stops_before_update(self):
        fake = _FakeNp(self.old, status=lambda sent, old: _echo_row(old, Edit=False))
        wiz, result, _f = self._press(self._weigh(0, 0.9), fake)
        self.assertEqual(fake.methods(), ["getStatusDocuments"])
        error = self._reopened(wiz, result)
        self.assertIn("does not allow changing waybill %s now" % NUMBER, error)
        self.assertTrue(self.picking.np_edit_blocked)
        self.assertEqual(self._seat_weights(), [0.4, 1.1])
        self.assertTrue(wiz.np_seats_locked)

    def test_status_no_longer_created_stops_before_update(self):
        fake = _FakeNp(self.old, status=lambda sent, old: _echo_row(old, StatusCode="5", Status="In transit"))
        wiz, result, _f = self._press(self._weigh(0, 0.9), fake)
        self.assertEqual(fake.methods(), ["getStatusDocuments"])
        self.assertIn("Waybill status 'In transit'", self._reopened(wiz, result))
        self.assertEqual(self.picking.np_state, "in_transit")
        self.assertFalse(self.picking.np_edit_blocked)

    def test_status_request_failure_lets_the_update_go(self):
        fake = _FakeNp(self.old, status=UserError("Nova Poshta: down"))
        _w, _result, _f = self._press(self._weigh(0, 0.9), fake)
        self.assertIn("update", fake.methods())
        self.assertEqual(self._seat_weights(), [0.9, 1.1])

    def test_edit_values_that_are_not_an_explicit_no_are_ignored(self):
        for value in (True, "true", "1", None, "", "maybe", 0):
            self.assertFalse(np_utils.np_flag_is_false(value), value)
        for value in (False, "false", "False", "0", " 0 "):
            self.assertTrue(np_utils.np_flag_is_false(value), value)
        row = _echo_row(self.old)                    # no Edit at all (the emulator)
        self.picking._np_apply_status_row(row)
        self.assertFalse(self.picking.np_edit_blocked)

    def test_already_printed_blocks_and_stays(self):
        fake = _FakeNp(self.old, update=UserError(
            "Nova Poshta error (InternetDocument.update): Document is already printed"))
        wiz, result, _f = self._press(self._weigh(0, 0.9), fake)
        self.assertIn("The label is printed.", self._reopened(wiz, result))
        self.assertTrue(self.picking.np_edit_blocked)        # kept although the request was rolled back
        self.assertEqual(self._seat_weights(), [0.4, 1.1])
        # sticky: a later Edit = true does not clear it
        self.picking._np_apply_status_row(_echo_row(self.old, Edit=True))
        self.picking._np_apply_status_row(_echo_row(self.old, Edit="true"))
        self.assertTrue(self.picking.np_edit_blocked)
        self.assertFalse(self.picking.np_can_edit)
        self.assertIn("The label is printed.", self.order.np_edit_waybill_hint)
        with patch(CALL, side_effect=_FakeNp(self.old)):
            form = self._form()
        self.assertTrue(form.np_seats_locked)
        self.assertEqual(form.np_waybill_status, "locked")

    def test_flag_cleared_when_the_waybill_is_deleted_or_created_again(self):
        self.picking._np_apply_status_row(_echo_row(self.old, Edit="false"))
        self.assertTrue(self.picking.np_edit_blocked)

        def delete(carrier, model, method, props=None):
            if method == "getStatusDocuments":
                return [{"Number": NUMBER, "StatusCode": "1", "Status": "Created"}]
            return [{"Ref": "doc-1"}]
        with patch(CALL, side_effect=delete):
            self.picking.cancel_shipment()
        self.assertFalse(self.picking.np_edit_blocked)
        # a stale flag never survives a new waybill of the transfer
        self.picking.np_edit_blocked = True
        with patch(CALL, side_effect=_fake_np()):
            self.carrier.novaposhta_send_shipping(self.picking)
        self.assertEqual(self.picking.np_ttn_number, NUMBER)
        self.assertFalse(self.picking.np_edit_blocked)

    def test_billable_weight_is_not_a_mismatch(self):
        props = dict(self.old, Weight="1.500")
        self.assertTrue(np_utils.waybill_row_diff({"DocumentWeight": "2.90"}, props)["DocumentWeight"]["ok"])
        self.assertTrue(np_utils.waybill_row_diff({"DocumentWeight": "1.5"}, props)["DocumentWeight"]["ok"])
        self.assertFalse(np_utils.waybill_row_diff({"DocumentWeight": "1.0"}, props)["DocumentWeight"]["ok"])
