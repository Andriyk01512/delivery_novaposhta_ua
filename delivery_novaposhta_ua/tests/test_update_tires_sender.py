"""19.0.1.53.0: 'Tires and wheels' and the sender point in InternetDocument.update (the window 'Change
waybill'). The API is mocked; what NP accepts is checked by the owner by hand (development notes)."""
import json
from unittest.mock import patch

from odoo.exceptions import UserError
from odoo.tests import tagged

from .test_ttn import CALL, _fake_np
from .test_update import NpWindowCase, _FakeNp, _echo_row


def _sent(fake):
    return [c[2] for c in fake.calls if c[1] == "update"]


@tagged("post_install", "-at_install")
class TestNpUpdateTires(NpWindowCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        Kinds = cls.env["np.tires.wheels"]
        cls.tyre = Kinds.create({"ref": "cd-1", "name": "Шина легкова R 15-17", "weight": 9.5, "kind": "Tires"})
        cls.wheel = Kinds.create({"ref": "cd-2", "name": "Диск легковий R 15-17", "weight": 8.0, "kind": "Wheels"})

    def _tires_picking(self, *rows):
        order = self._confirmed_order()
        order.write(dict(order._np_cargo_detail_write_vals([{"kind": k, "amount": a} for k, a in rows]),
                         np_cargo_type="TiresWheels", np_declared_value=1000))
        picking = order.picking_ids
        with patch(CALL, side_effect=_fake_np()):
            self._validate(picking)
        return picking

    def _press(self, picking, change):
        """Open the window of the order of `picking`, `change(form)`, press 'Update'."""
        old = json.loads(picking.np_doc_payload)
        fake = _FakeNp(old)
        with patch(CALL, side_effect=_FakeNp(old)):
            form = self._form(picking.sale_id)
            change(form)
            wiz = form.save()
        status = (wiz.np_waybill_status, wiz.np_waybill_status_text)
        with patch(CALL, side_effect=fake):
            wiz.button_confirm()
        return status, fake

    def test_tires_waybill_is_editable(self):
        picking = self._tires_picking((self.tyre, 4))
        self.assertEqual(json.loads(picking.np_doc_payload)["CargoDetails"],
                         [{"CargoDescription": "cd-1", "Amount": "4"}])
        self.assertEqual(picking._np_edit_problems(), ([], []))
        self.assertTrue(picking.sale_id.np_can_edit_waybill)

    def test_change_quantity_and_add_a_kind(self):
        picking = self._tires_picking((self.tyre, 4))

        def change(form):
            with form.np_cargo_detail_ids.edit(0) as row:
                row.np_amount = 2
            with form.np_cargo_detail_ids.new() as row:
                row.np_tires_wheels_id = self.wheel
                row.np_amount = 2
        (status, text), fake = self._press(picking, change)
        self.assertEqual(status, "update")
        self.assertIn("Tires and wheels: Шина легкова R 15-17 × 4 → Шина легкова R 15-17 × 2, "
                      "Диск легковий R 15-17 × 2", text)
        sent = _sent(fake)[0]
        self.assertEqual(sent["CargoType"], "TiresWheels")
        self.assertEqual(sent["CargoDetails"], [{"CargoDescription": "cd-1", "Amount": "2"},
                                                {"CargoDescription": "cd-2", "Amount": "2"}])
        self.assertEqual(sent["Weight"], "35.000")                    # as at creation: the directory weight
        self.assertEqual(sent["OptionsSeat"], [{"weight": "35.000"}])
        self.assertEqual(json.loads(picking.np_doc_payload)["CargoDetails"], sent["CargoDetails"])
        self.assertEqual(len(picking.sale_id.np_cargo_detail_ids), 2)  # the order follows the waybill

    def test_tires_to_parcel(self):
        picking = self._tires_picking((self.tyre, 4))

        def change(form):
            form.np_cargo_type = "Parcel"
        (status, _text), fake = self._press(picking, change)
        self.assertEqual(status, "update")
        sent = _sent(fake)[0]
        self.assertEqual(sent["CargoType"], "Parcel")
        self.assertNotIn("CargoDetails", sent)                         # removed, as a new parcel has none
        self.assertNotIn("CargoDetails", json.loads(picking.np_doc_payload))

    def test_parcel_to_tires(self):
        def change(form):
            form.np_cargo_type = "TiresWheels"
            with form.np_cargo_detail_ids.edit(0) as row:
                row.np_tires_wheels_id = self.tyre
                row.np_amount = 4
        (status, _text), fake = self._press(self.picking, change)
        self.assertEqual(status, "update")
        sent = _sent(fake)[0]
        self.assertEqual((sent["CargoType"], sent["CargoDetails"], sent["Weight"]),
                         ("TiresWheels", [{"CargoDescription": "cd-1", "Amount": "4"}], "38.000"))
        self.assertEqual(sent["OptionsSeat"], [{"weight": "38.000"}])

    def _press_with_status(self, picking, change, seats_shown):
        """'Update' where getStatusDocuments shows `seats_shown` places; returns (result, note)."""
        old = json.loads(picking.np_doc_payload)
        fake = _FakeNp(old, status=lambda sent, _old: _echo_row(sent, SeatsAmount=seats_shown))
        with patch(CALL, side_effect=_FakeNp(old)):
            form = self._form(picking.sale_id)
            change(form)
            wiz = form.save()
        with patch(CALL, side_effect=fake):
            result = wiz.button_confirm()
        return result, " ".join(picking.message_ids.mapped("body"))

    def test_tires_every_piece_is_a_place_no_mismatch(self):
        """Real API, 03.12.2026: 4 tires sent as one place, NP shows SeatsAmount 4: not a mismatch."""
        picking = self._tires_picking((self.tyre, 4))

        def change(form):
            form.np_declared_value = 1500
        result, note = self._press_with_status(picking, change, "4")
        self.assertEqual(result["params"]["type"], "success")
        self.assertNotIn("SeatsAmount", note)

    def test_tires_two_kinds_sum_of_pieces(self):
        picking = self._tires_picking((self.tyre, 4), (self.wheel, 2))

        def change(form):
            form.np_declared_value = 1500
        result, note = self._press_with_status(picking, change, "6")
        self.assertEqual(result["params"]["type"], "success")
        self.assertNotIn("SeatsAmount", note)
        result, note = self._press_with_status(picking, lambda form: setattr(form, "np_declared_value", 1600), "5")
        self.assertEqual(result["params"]["type"], "warning")      # 6 pieces sent, NP shows 5: a mismatch
        self.assertIn("SeatsAmount", note)

    def test_parcel_real_mismatch_of_places_stays(self):
        result, note = self._press_with_status(self.picking, lambda form: setattr(form, "np_declared_value", 1500), "3")
        self.assertEqual(result["params"]["type"], "warning")
        self.assertIn("SeatsAmount", note)

    def test_expected_seats_amount(self):
        from ..models import np_utils
        tires = {"CargoType": "TiresWheels", "SeatsAmount": "1",
                 "CargoDetails": [{"CargoDescription": "cd-1", "Amount": "4"}, {"CargoDescription": "cd-2", "Amount": "2"}]}
        self.assertEqual(np_utils.expected_seats_amount(tires), "6")
        self.assertEqual(np_utils.expected_seats_amount({"CargoType": "Parcel", "SeatsAmount": "2"}), "2")
        self.assertTrue(np_utils.waybill_row_diff({"SeatsAmount": "6"}, tires)["SeatsAmount"]["ok"])
        self.assertFalse(np_utils.waybill_row_diff({"SeatsAmount": "1"}, tires)["SeatsAmount"]["ok"])

    def test_order_differs_by_tires_is_sent(self):
        picking = self._tires_picking((self.tyre, 4))
        order = picking.sale_id
        order.write(order._np_cargo_detail_write_vals([{"kind": self.tyre, "amount": 2}]))
        row = next(r for r in picking._np_order_waybill_diff() if r["key"] == "cargo_details")
        self.assertTrue(row["transferable"])


@tagged("post_install", "-at_install")
class TestNpUpdateSenderPoint(NpWindowCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        Warehouse = cls.env["np.warehouse"]
        cls.kyiv_branch = Warehouse.create({
            "ref": "wh-s2", "name": "Відділення №7", "city_id": cls.sender_city.id, "kind": "branch"})
        cls.lviv = cls.env["np.city"].create({"ref": "city-lviv", "name": "Львів"})
        cls.lviv_branch = Warehouse.create({
            "ref": "wh-lviv", "name": "Відділення №3", "city_id": cls.lviv.id, "kind": "branch"})
        cls.lviv_locker = Warehouse.create({
            "ref": "pm-lviv", "name": "Поштомат №106", "city_id": cls.lviv.id, "kind": "postomat"})
        cls.carrier.np_sender_extra_point_ids = cls.kyiv_branch | cls.lviv_branch | cls.lviv_locker

    def _window_with_point(self, point, **vals):
        with patch(CALL, side_effect=_FakeNp(self.old)):
            form = self._form()
            form.np_sender_saved_id = point
            for name, value in vals.items():
                setattr(form, name, value)
            return form.save()

    def _press(self, wiz):
        fake = _FakeNp(self.old)
        with patch(CALL, side_effect=fake):
            result = wiz.button_confirm()
        return result, fake

    def test_window_opens_with_the_point_of_the_waybill_and_it_is_editable(self):
        with patch(CALL, side_effect=_FakeNp(self.old)):
            form = self._form()
        self.assertEqual(form.np_sender_warehouse_id.ref, self.old["SenderAddress"])
        form.np_sender_saved_id = self.kyiv_branch                     # not read only any more
        self.assertEqual(form.np_sender_warehouse_id, self.kyiv_branch)

    def test_other_branch_in_the_same_city(self):
        wiz = self._window_with_point(self.kyiv_branch)
        self.assertEqual(wiz.np_waybill_status, "update")
        self.assertIn("From: Відділення №5 → Відділення №7", wiz.np_waybill_status_text)
        _result, fake = self._press(wiz)
        sent = _sent(fake)[0]
        self.assertEqual((sent["SenderAddress"], sent["CitySender"]), ("wh-s2", self.old["CitySender"]))
        for key in ("Sender", "ContactSender", "SendersPhone"):         # always of the delivery method
            self.assertEqual(sent[key], self.old[key])
        self.assertEqual(json.loads(self.picking.np_doc_payload)["SenderAddress"], "wh-s2")
        self.assertEqual(self.order.np_sender_warehouse_id, self.kyiv_branch)   # the order follows
        self.assertEqual(self.order.np_sender_point_id, self.kyiv_branch)
        self.assertIn("Відділення №7", " ".join(self.picking.message_ids.mapped("body")))

    def test_branch_in_another_city(self):
        wiz = self._window_with_point(self.lviv_branch)
        _result, fake = self._press(wiz)
        sent = _sent(fake)[0]
        self.assertEqual((sent["SenderAddress"], sent["CitySender"]), ("wh-lviv", "city-lviv"))
        # the price of the window is asked from the new city too
        prices = [c[2] for c in fake.calls if c[1] == "getDocumentPrice"]
        self.assertTrue(all(p["CitySender"] == "city-lviv" for p in prices))

    def test_to_parcel_locker_note_of_six_hours(self):
        wiz = self._window_with_point(self.lviv_locker)
        self.assertTrue(wiz.np_from_postomat)
        self.assertIn("6 hours", wiz.np_sender_note)

    def test_to_parcel_locker_limits_block_before_sending(self):
        wiz = self._window_with_point(self.lviv_locker, np_declared_value=12000)
        self.assertEqual(wiz.np_waybill_status, "invalid")
        self.assertIn("Поштомат №106", wiz.np_waybill_status_text)
        fake = _FakeNp(self.old)
        with patch(CALL, side_effect=fake), self.assertRaisesRegex(UserError, "sending from a parcel locker"):
            wiz.button_confirm()
        self.assertEqual(_sent(fake), [])
        self.assertEqual(json.loads(self.picking.np_doc_payload), self.old)

    def test_same_point_is_not_checked_as_a_new_one(self):
        """The rules of a new point apply only when the point changes (the same point: NP decides)."""
        self.sender_branch.deny_to_select = True
        wiz = self._window_with_point(self.sender_branch, np_total_weight=5)
        _result, fake = self._press(wiz)
        self.assertEqual(_sent(fake)[0]["SenderAddress"], self.old["SenderAddress"])

    def test_no_point_in_the_window_keeps_the_point_of_the_waybill(self):
        with patch(CALL, side_effect=_FakeNp(self.old)):
            wiz = self._form().save()
        wiz.np_sender_warehouse_id = False
        props = self.carrier._np_update_props(self.picking, wiz)
        self.assertEqual((props["SenderAddress"], props["CitySender"]),
                         (self.old["SenderAddress"], self.old["CitySender"]))

    def test_view_only_window_keeps_the_point_of_the_waybill(self):
        self.picking.np_edit_blocked = True
        self.order.np_sender_warehouse_id = self.lviv_branch           # e.g. changed in the order earlier
        with patch(CALL, side_effect=_FakeNp(self.old)):
            wiz = self._form().save()
        self.assertTrue(wiz.np_view_only)
        self.assertEqual(wiz.np_sender_warehouse_id.ref, self.old["SenderAddress"])
        self.assertIsNotNone(wiz._np_sender_payload())                 # the rules of the waybill's point

    def test_order_differs_by_the_point(self):
        self.order.np_sender_warehouse_id = self.lviv_branch
        row = next(r for r in self.picking._np_order_waybill_diff() if r["key"] == "sender")
        self.assertEqual((row["order"], row["waybill"], row["transferable"]),
                         (self.lviv_branch.display_name, self.sender_branch.display_name, True))
