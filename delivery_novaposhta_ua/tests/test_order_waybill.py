import json
from unittest.mock import patch

from odoo import fields
from odoo.exceptions import UserError
from odoo.tests import new_test_user, tagged

from .test_ttn import CALL, NpWaybillCase, _fake_np
from .test_update import NpWindowCase, _FakeNp


@tagged("post_install", "-at_install")
class TestNpOrderWaybillDiff(NpWaybillCase):
    """The sales order compared with the waybill as sent (np_doc_payload). No network."""

    def setUp(self):
        super().setUp()
        self.picking = self._confirmed_order().picking_ids
        with patch(CALL, side_effect=_fake_np()):
            self._validate(self.picking)
        self.order = self.picking.sale_id

    def _diff(self):
        return {row["key"]: row for row in self.picking._np_order_waybill_diff()}

    def test_same_as_created(self):
        self.assertEqual(self._diff(), {})
        self.assertFalse(self.picking._np_order_diff_text())

    def test_no_snapshot_no_diff(self):
        self.picking.np_doc_payload = False
        self.order.np_total_weight = 9
        self.assertEqual(self._diff(), {})

    def test_weight(self):
        self.order.np_total_weight = 5.25
        row = self._diff()["weight"]
        self.assertTrue(row["transferable"])
        self.assertEqual((row["order"], row["waybill"]), ("5.250 kg", "4.600 kg"))

    def test_weight_below_minimum_is_compared_as_sent(self):
        """The waybill gets at least 0.1 kg: an order weight of 0.05 means the same waybill weight."""
        self.picking.np_doc_payload = self.picking.np_doc_payload.replace('"Weight": "4.600"', '"Weight": "0.100"')
        self.order.np_total_weight = 0.05
        self.assertNotIn("weight", self._diff())

    def test_declared_value(self):
        self.order.np_declared_value = 1234.2
        row = self._diff()["cost"]
        self.assertTrue(row["transferable"])
        self.assertEqual(row["order"], "1,235 UAH")   # whole hryvnia, rounded up, as in the waybill

    def test_phone_formats_are_equal(self):
        self.order.np_recipient_phone = "+38 (067) 123-45-67"
        self.assertNotIn("recipient_phone", self._diff())
        self.order.np_recipient_phone = "0991112233"
        row = self._diff()["recipient_phone"]
        self.assertEqual((row["order"], row["waybill"]), ("+380991112233", "+380671234567"))
        self.assertTrue(row["transferable"])

    def test_payer(self):
        self.order.np_payer_type = "Sender"
        row = self._diff()["payer_type"]
        self.assertTrue(row["transferable"])
        self.assertEqual((row["order"], row["waybill"]), ("Sender", "Recipient"))

    def test_third_person_is_not_transferable(self):
        self.order.np_payer_type = "ThirdPerson"
        self.assertFalse(self._diff()["payer_type"]["transferable"])

    def test_city_and_branch_not_transferable(self):
        city = self.env["np.city"].create({"ref": "city-2", "name": "Одеса"})
        branch = self.env["np.warehouse"].create({"ref": "wh-2", "name": "Відділення №7", "city_id": city.id})
        self.order.write({"np_city_id": city.id, "np_warehouse_id": branch.id})
        diff = self._diff()
        self.assertEqual((diff["city"]["order"], diff["city"]["waybill"]), ("Одеса", "Львів"))
        self.assertEqual(diff["warehouse"]["waybill"], "Відділення №1")
        self.assertFalse(diff["city"]["transferable"] or diff["warehouse"]["transferable"])

    def test_delivery_kind_address(self):
        self.order.write({"np_delivery_kind": "address", "np_street_id": self.street.id, "np_house": "1"})
        diff = self._diff()
        self.assertEqual((diff["delivery_kind"]["order"], diff["delivery_kind"]["waybill"]), ("Address", "Branch"))
        self.assertNotIn("warehouse", diff)
        self.assertFalse(diff["delivery_kind"]["transferable"])

    def test_parcel_locker_vs_branch(self):
        locker = self.env["np.warehouse"].create({"ref": "wh-p", "name": "Поштомат №9", "city_id": self.city.id})
        self.assertEqual(locker.kind, "postomat")   # by the name
        self.order.write({"np_delivery_kind": "postomat", "np_warehouse_id": locker.id})
        diff = self._diff()
        self.assertEqual(diff["delivery_kind"]["order"], "Parcel locker")
        self.assertIn("warehouse", diff)

    def test_cash_on_delivery(self):
        self.order.write({"np_cod": True, "np_cod_amount": 700})
        row = self._diff()["cod"]
        self.assertEqual((row["order"], row["waybill"]), ("700 UAH", "No"))
        self.assertFalse(row["transferable"])

    def test_cargo_type_and_box(self):
        self.order.write({"np_cargo_type": "Pallet", "np_package_type_id": self.box.id, "np_volume": 0.006})
        diff = self._diff()
        self.assertFalse(diff["cargo_type"]["transferable"])
        self.assertEqual(diff["package"]["order"], "30×20×10 cm, 0.006 m³")
        self.assertFalse(diff["package"]["transferable"])

    def test_diff_text(self):
        self.order.write({"np_payer_type": "Sender", "np_total_weight": 5})
        self.assertEqual(
            self.picking._np_order_diff_text(),
            "Weight: in the order 5.000 kg, in the waybill 4.600 kg; "
            "Delivery payer: in the order Sender, in the waybill Recipient")

    def test_request_of_new_waybill_unchanged(self):
        """The shared helpers give the same request as before (weight, seat, declared value)."""
        payload = self.picking._np_payload_dict()
        mine = self.carrier._np_order_waybill_values(self.order)
        self.assertEqual((mine["Weight"], mine["Cost"]), (payload["Weight"], payload["Cost"]))
        self.assertEqual(mine["seat"], payload["OptionsSeat"][0])


@tagged("post_install", "-at_install")
class TestNpOrderTab(NpWindowCase):
    """Nova Poshta tab of the order and the transfer: hints, difference, the window button."""

    def test_one_editable_waybill(self):
        self.assertTrue(self.order.np_can_edit_waybill)
        self.assertFalse(self.order.np_edit_waybill_hint)
        self.assertFalse(self.order.np_waybill_diff)
        self.assertFalse(hasattr(self.order, "action_np_edit_waybill"))
        self.assertNotIn("np.waybill.edit.wizard", self.env)

    def test_difference_hint(self):
        self.order.np_payer_type = "Sender"
        self.assertEqual(
            self.order.np_waybill_diff,
            "The order data differs from the waybill: Delivery payer: in the order Sender, in the waybill Recipient.")

    def test_editing_off_gray_reason(self):
        self.carrier.np_allow_edit = False
        self.order.np_payer_type = "Sender"
        self.assertFalse(self.order.np_can_edit_waybill)
        self.assertEqual(self.order.np_edit_waybill_hint,
                         "Editing waybills is off in the settings of the delivery method.")
        self.assertTrue(self.order.np_waybill_diff)   # the difference is still worth knowing

    def test_not_created_explained(self):
        self.picking.np_state = "in_transit"
        self.assertFalse(self.order.np_can_edit_waybill)
        self.assertEqual(self.order.np_edit_waybill_hint,
                         "Waybill status 'In transit': the parcel is already handed over, changes are not possible.")

    def test_cod_waybill_editable(self):
        order = self._picking(cod=True).sale_id
        self.assertTrue(order.np_can_edit_waybill)
        self.assertFalse(order.np_edit_waybill_hint)

    def test_several_waybills_only_hint(self):
        second = self.picking.copy({"sale_id": self.order.id})
        second.write({"np_ttn_number": "20450000000002", "np_ttn_ref": "doc-2", "np_state": "created",
                      "np_doc_payload": self.picking.np_doc_payload})
        several = "The order has several waybills. Changing is available only for an order with one waybill."
        self.assertFalse(self.order.np_can_edit_waybill)
        self.assertEqual(self.order.np_edit_waybill_hint, several)
        self.assertFalse(self.order.np_waybill_diff)
        self.assertFalse(self.picking.np_can_edit)
        self.assertEqual(self.picking.np_edit_hint, several)
        with self.assertRaises(UserError):
            self.picking.action_np_open_price_window()
        wiz = self._window()
        self.assertEqual(wiz.np_waybill_status, "locked")
        self.assertEqual(wiz.np_waybill_status_text, several)
        fake = _FakeNp(self.old)
        with patch(CALL, side_effect=fake), self.assertRaises(UserError):
            wiz.button_confirm()
        self.assertEqual(fake.methods(), [])

    def test_cancelled_waybill_does_not_count(self):
        self.picking.write({"np_ttn_number": False, "np_ttn_ref": False, "np_state": "cancelled"})
        self.assertFalse(self.order.np_can_edit_waybill)
        self.assertFalse(self.order.np_edit_waybill_hint)

    def test_order_without_waybill(self):
        order = self._order()
        order.carrier_id = self.carrier
        self.assertFalse(order.np_can_edit_waybill or order.np_edit_waybill_hint or order.np_waybill_diff)

    def test_transfer_opens_the_order_window(self):
        self.assertTrue(self.picking.np_can_edit)
        self.assertFalse(self.picking.np_edit_hint)
        self.picking.np_status_date = fields.Datetime.now()   # fresh: no status request
        with patch(CALL, side_effect=AssertionError("no request")):
            action = self.picking.action_np_open_price_window()
        self.assertEqual(action["res_model"], "choose.delivery.carrier")
        self.assertEqual((action["context"]["default_order_id"], action["context"]["default_carrier_id"]),
                         (self.order.id, self.carrier.id))
        self.assertEqual(action["name"], "Change waybill")

    def test_salesman_updates_from_order(self):
        salesman = new_test_user(self.env, "np_sale_edit", groups="sales_team.group_sale_salesman")
        self.order.user_id = salesman
        self.env = self.env(user=salesman)
        _w, result, _f = self._update(order=self.order.with_user(salesman), np_payer_type="Sender")
        self.assertEqual(result["params"]["type"], "success")
        self.assertEqual(json.loads(self.picking.sudo().np_doc_payload)["PayerType"], "Sender")
        self.assertFalse(self.order.np_waybill_diff)


@tagged("post_install", "-at_install")
class TestNpDocWeight(NpWindowCase):
    """'Weight in the waybill' of the transfer: the stored waybill data, not the products."""

    def test_weight_from_snapshot_and_after_edit(self):
        self.assertEqual(self.picking.np_doc_weight, 4.6)
        self._update(np_total_weight=2)
        self.assertEqual(self.picking.np_doc_weight, 2.0)

    def test_empty_without_snapshot(self):
        self.picking.np_doc_payload = False
        self.assertEqual(self.picking.np_doc_weight, 0.0)
