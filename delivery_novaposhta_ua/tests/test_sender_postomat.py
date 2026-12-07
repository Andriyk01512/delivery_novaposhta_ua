"""Sending FROM a parcel locker (Nova Poshta API docs, task 18)."""
import json
from unittest.mock import patch

from odoo.exceptions import UserError
from odoo.tests import Form, tagged

from .test_multi_seat import NpMultiSeatCase
from .test_ttn import NpWaybillCase, _fake_np
from .test_update import NpWindowCase, _FakeNp

CALL = "odoo.addons.delivery_novaposhta_ua.models.np_api_client.NpApiClient.call"


class NpSenderLockerCase(NpWaybillCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        Warehouse = cls.env["np.warehouse"]
        cls.sender_locker = Warehouse.create({
            "ref": "pm-s", "name": "Поштомат №77", "city_id": cls.sender_city.id, "kind": "postomat"})
        cls.locker = Warehouse.create({
            "ref": "wh-p1", "name": "Поштомат Нова Пошта №5", "city_id": cls.city.id, "kind": "postomat"})
        cls.big_box = cls.env["stock.package.type"].create({
            "name": "Box 70x30x20", "packaging_length": 700, "width": 300, "height": 200, "base_weight": 0.3})

    def _from_locker(self):
        self.carrier.write({"np_sender_kind": "postomat", "np_sender_warehouse_id": self.sender_locker.id})

    def _picking(self, kind="warehouse", warehouse=None, **vals):
        order = self._confirmed_order()
        order.write(dict({
            "np_delivery_kind": kind, "np_warehouse_id": (warehouse or self.branch).id,
            "np_cargo_type": "Parcel", "np_declared_value": 1000, "np_total_weight": 4.6,
            "np_packaging_kind": "own", "np_package_type_id": self.box.id, "np_volume": 0.006,
        }, **vals))
        return order.picking_ids

    def _send(self, picking):
        with patch(CALL, side_effect=_fake_np()) as call:
            self.carrier._np_send_one(picking)
        return call.call_args_list[-1].args[3]

    def _refused(self, picking):
        with patch(CALL, side_effect=_fake_np()) as call, self.assertRaises(UserError) as ctx:
            self.carrier._np_send_one(picking)
        call.assert_not_called()       # nothing is created in NP, not even the recipient
        return str(ctx.exception.args[0])


@tagged("post_install", "-at_install")
class TestNpSenderKind(NpSenderLockerCase):

    def test_default_is_a_branch(self):
        product = self.env["product.product"].create({"name": "NP 2", "type": "service"})
        carrier = self.env["delivery.carrier"].create(
            {"name": "NP 2", "delivery_type": "novaposhta", "product_id": product.id})
        self.assertEqual(carrier.np_sender_kind, "branch")
        self.assertFalse(self.carrier._np_sender_postomat())

    def test_changing_the_kind_resets_a_point_of_the_other_class(self):
        self.carrier.np_sender_kind = "postomat"
        self.carrier._onchange_np_sender_kind()
        self.assertFalse(self.carrier.np_sender_warehouse_id)       # the branch is not a parcel locker
        self.carrier.np_sender_warehouse_id = self.sender_locker
        self.carrier._onchange_np_sender_kind()
        self.assertEqual(self.carrier.np_sender_warehouse_id, self.sender_locker)
        self.carrier.np_sender_kind = "branch"
        self.carrier._onchange_np_sender_kind()
        self.assertFalse(self.carrier.np_sender_warehouse_id)

    def test_point_of_the_wrong_class_stops_the_waybill(self):
        self.carrier.np_sender_kind = "postomat"                 # the branch stays chosen
        self.assertIn("is not a parcel locker", self._refused(self._picking()))
        self.carrier.write({"np_sender_kind": "branch", "np_sender_warehouse_id": self.sender_locker.id})
        self.assertIn("is not a branch", self._refused(self._picking()))

    def test_point_of_a_stored_waybill(self):
        self.assertTrue(self.carrier._np_sender_postomat({"SenderAddress": "pm-s"}))
        self.assertFalse(self.carrier._np_sender_postomat({"SenderAddress": "wh-s"}))
        self.assertFalse(self.carrier._np_sender_postomat({"SenderAddress": "unknown"}))
        self.assertFalse(self.carrier._np_sender_postomat({}))
        self.carrier.prod_environment = True                     # the directory of the other mode
        self.assertFalse(self.carrier._np_sender_postomat({"SenderAddress": "pm-s"}))


@tagged("post_install", "-at_install")
class TestNpSenderLockerWaybill(NpSenderLockerCase):

    def setUp(self):
        super().setUp()
        self._from_locker()

    def test_payload_has_the_parcel_locker_as_sender_address(self):
        props = self._send(self._picking())
        self.assertEqual((props["SenderAddress"], props["CitySender"]), ("pm-s", "city-s"))
        self.assertEqual(props["ServiceType"], "WarehouseWarehouse")
        self.assertEqual((props["SeatsAmount"], len(props["OptionsSeat"])), ("1", 1))
        self.assertNotIn("SenderWarehouseIndex", props)          # not sent (owner's decision, 22.11.2026)

    def test_price_request_is_the_same_as_from_a_branch(self):
        order = self._picking().sale_id
        from_locker = self.carrier._np_price_props(order, order._np_rate_values())
        self.carrier.write({"np_sender_kind": "branch", "np_sender_warehouse_id": self.sender_branch.id})
        self.assertEqual(from_locker, self.carrier._np_price_props(order, order._np_rate_values()))

    def test_declared_value_limit_is_10000(self):
        self.assertEqual(self._picking(np_declared_value=10000).sale_id._np_send_blockers(), [])
        text = self._refused(self._picking(np_declared_value=10001))
        self.assertIn("sending from a parcel locker (10000 UAH)", text)

    def test_both_parcel_lockers_take_the_lower_limit(self):
        picking = self._picking("postomat", self.locker, np_declared_value=15000)
        self.assertIn("(10000 UAH)", self._refused(picking))

    def test_weight_dimensions_and_cargo_type(self):
        self.assertIn("20 kg", self._refused(self._picking(np_total_weight=20.5)))
        self.assertIn("60 x 40 x 30", self._refused(self._picking(np_package_type_id=self.big_box.id)))
        self.assertIn("From a parcel locker Nova Poshta sends only",
                      self._refused(self._picking(np_cargo_type="Pallet")))

    def test_documents_need_dimensions(self):
        no_dims = dict(np_cargo_type="Documents", np_total_weight=0.5, np_package_type_id=False, np_volume=0)
        self.assertIn("for documents too", self._refused(self._picking(**no_dims)))
        props = self._send(self._picking(**dict(no_dims, np_length_cm=30, np_width_cm=20, np_height_cm=1)))
        seat = props["OptionsSeat"][0]
        self.assertEqual((seat["volumetricLength"], seat["volumetricWidth"], seat["volumetricHeight"]),
                         ("30", "20", "1"))

    def test_second_place_is_refused(self):
        order = self._picking().sale_id
        seat = {"packaging_kind": "own", "package": self.box, "dims_cm": [30, 20, 10], "goods_weight": 1.0,
                "box_weight": 0.0, "weight": 1.0, "is_manual": False, "contents": {}}
        order.write(order._np_seat_write_vals([seat, dict(seat)]))
        self.assertTrue(any("Sending from a parcel locker takes one place" in m for m in order._np_send_blockers()))

    def test_cash_on_delivery_is_allowed(self):
        # accepted by the real API from a parcel locker (22.11.2026, live checklist item 19): no warning
        picking = self._picking(np_cod=True, np_cod_amount=700, np_declared_value=1000)
        self.assertEqual(picking.sale_id._np_send_blockers(), [])
        self.assertFalse(picking.sale_id._np_cargo_warning())
        props = self._send(picking)
        self.assertEqual(props["BackwardDeliveryData"][0]["RedeliveryString"], "700")

    def test_rules_do_not_apply_when_sending_from_a_branch(self):
        self.carrier.write({"np_sender_kind": "branch", "np_sender_warehouse_id": self.sender_branch.id})
        order = self._picking(np_declared_value=15000, np_cod=True).sale_id
        self.assertEqual(order._np_send_blockers(), [])
        self.assertNotIn("parcel locker", order._np_cargo_warning() or "")


@tagged("post_install", "-at_install")
class TestNpSenderLockerWindow(NpMultiSeatCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.sender_locker = cls.env["np.warehouse"].create({
            "ref": "pm-s", "name": "Поштомат №77", "city_id": cls.sender_city.id, "kind": "postomat"})

    def _from_locker(self):
        self.carrier.write({"np_sender_kind": "postomat", "np_sender_warehouse_id": self.sender_locker.id})

    def test_note_and_one_place_for_a_branch_of_the_recipient(self):
        self._from_locker()
        order = self._order_of((self.coaster, 3), (self.vase, 1))
        with self._only_boxes():
            form = self._form(order)
            self._fill(form)
        self.assertEqual(form.np_pack_status, "multi_seat_postomat")   # the packing of a parcel locker
        self.assertIn("Sent from the parcel locker Поштомат №77", form.np_sender_note)
        self.assertIn("calculated as from a branch", form.np_sender_note)
        self.assertIn("within 6 hours", form.np_sender_note)

    def test_no_note_from_a_branch(self):
        order = self._order_of((self.coaster, 3), (self.vase, 1))
        with self._only_boxes():
            form = self._form(order)
            self._fill(form)
        self.assertEqual(form.np_pack_status, "ok_multi")
        self.assertFalse(form.np_sender_note)

    def test_second_place_is_refused_in_the_window(self):
        order, wiz = self._split_window()        # two places to a branch, sent from a branch
        self._from_locker()
        form = Form(wiz)
        with form.np_seat_ids.edit(0) as row:     # changed by hand: no automatic packing any more
            row.np_weight = 1.0
        # the window keeps the point it was opened with (19.0.1.46.0): the parcel locker is chosen in it
        form.np_sender_kind = "postomat"
        form.np_sender_warehouse_id = self.sender_locker
        self.assertIn("Sending from a parcel locker takes one place", form.np_cargo_warning)
        wiz = form.save()
        with patch(CALL) as call, self.assertRaisesRegex(UserError, "Sending from a parcel locker takes one place"):
            wiz.button_confirm()
        call.assert_not_called()
        with self.assertRaisesRegex(UserError, "Sending from a parcel locker takes one place"):
            wiz.update_price()

    def _order_with_waybill(self, sender_ref):
        order = self._order_of((self.coaster, 1))
        order.write({"np_delivery_kind": "warehouse", "np_city_id": self.city.id,
                     "np_warehouse_id": self.branch.id})
        order.action_confirm()
        order.picking_ids.write({"np_ttn_number": "20450000000001", "np_ttn_ref": "doc-1", "np_state": "created",
                                 "np_doc_payload": json.dumps({"SenderAddress": sender_ref})})
        return order

    def test_created_waybill_is_checked_by_its_own_point(self):
        order = self._order_with_waybill("pm-s")          # created from the parcel locker
        form = self._form(order)
        self.assertIn("Поштомат №77", form.np_sender_note)
        self._from_locker()
        order = self._order_with_waybill("wh-s")          # created from a branch, the setting changed later
        self.assertFalse(self._form(order).np_sender_note)

    def test_documents_from_a_parcel_locker_keep_typed_dimensions(self):
        self._from_locker()
        order = self._order_of((self.coaster, 1))
        form = self._form(order)
        self._fill(form)
        form.np_cargo_type = "Documents"
        self.assertTrue(form.np_from_postomat)            # the dimensions row is shown for documents
        form.np_length_cm, form.np_width_cm, form.np_height_cm = 30, 20, 1
        wiz = form.save()
        self.assertEqual(wiz._np_rate_values()["dims_cm"], [30, 20, 1])
        self.assertAlmostEqual(wiz._np_rate_values()["volume_m3"], 0.0006)


@tagged("post_install", "-at_install")
class TestNpSenderLockerUpdate(NpWindowCase):
    """A created waybill keeps its own sender point: the rules come from its stored request."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.sender_locker = cls.env["np.warehouse"].create({
            "ref": "pm-s", "name": "Поштомат №77", "city_id": cls.sender_city.id, "kind": "postomat"})
        cls.carrier.write({"np_sender_kind": "postomat", "np_sender_warehouse_id": cls.sender_locker.id})

    def _confirmed_order(self, carrier=None, cod=False):
        order = super()._confirmed_order(carrier, cod)
        # a parcel locker needs the dimensions of the parcel
        order.write({"np_packaging_kind": "own", "np_package_type_id": self.box.id, "np_volume": 0.006})
        return order

    def test_waybill_from_a_parcel_locker_keeps_its_point_and_rules(self):
        self.assertEqual(self.old["SenderAddress"], "pm-s")
        # the delivery method sends from a branch now: the created waybill still follows its parcel locker
        self.carrier.write({"np_sender_kind": "branch", "np_sender_warehouse_id": self.sender_branch.id})
        wiz, _result, fake = self._update(np_declared_value=15000)
        self.assertIn("sending from a parcel locker (10000 UAH)", wiz.np_cargo_warning)
        self.assertIn("Поштомат №77", wiz.np_sender_note)
        self.assertEqual(fake.sent["SenderAddress"], "pm-s")        # update never changes the sender point
        self.assertEqual(fake.sent["Cost"], "15000")                 # a warning only: Nova Poshta decides

    def test_second_place_of_a_waybill_from_a_parcel_locker_is_refused(self):
        with patch(CALL, side_effect=_FakeNp(self.old)):
            form = self._form()
            with form.np_seat_ids.new() as row:
                row.np_weight = 1.0
                row.np_length_cm, row.np_width_cm, row.np_height_cm = 20, 15, 10
            wiz = form.save()
        with patch(CALL) as call, self.assertRaisesRegex(UserError, "Sending from a parcel locker takes one place"):
            wiz.button_confirm()
        call.assert_not_called()


@tagged("post_install", "-at_install")
class TestNpDeletedByNp(NpSenderLockerCase):
    """NP deletes a waybill itself (status 2), e.g. from a parcel locker not handed in within 6 hours."""

    def setUp(self):
        super().setUp()
        self._from_locker()
        self.picking = self._picking()
        with patch(CALL, side_effect=_fake_np()):
            self._validate(self.picking)

    def _status(self, code="2", text="Видалено"):
        def fake(carrier, model, method, props=None):
            if (model, method) == ("TrackingDocument", "getStatusDocuments"):
                return [{"Number": "20450000000001", "StatusCode": code, "Status": text}]
            raise AssertionError("unexpected call %s.%s" % (model, method))
        return fake

    def test_status_deleted_keeps_the_number_and_stops_polling(self):
        with patch(CALL, side_effect=self._status()):
            self.picking.action_np_refresh_status()
        self.assertEqual((self.picking.np_state, self.picking.np_status_final), ("cancelled", True))
        self.assertEqual(self.picking.np_ttn_number, "20450000000001")     # shown until the manager removes it
        self.assertFalse(self.picking.sale_id._np_waybill_pickings())     # the order has no live waybill
        self.assertFalse(self.picking.np_can_edit)

    def test_cancel_after_np_deleted_sends_no_delete_and_allows_a_new_waybill(self):
        with patch(CALL, side_effect=self._status()) as call:
            self.picking.cancel_shipment()
        self.assertEqual([c.args[2] for c in call.call_args_list], ["getStatusDocuments"])   # no delete
        self.assertFalse(self.picking.np_ttn_number or self.picking.carrier_tracking_ref)
        self.assertEqual(self.picking.np_state, "cancelled")
        self.assertIn("has already deleted", " ".join(self.picking.message_ids.mapped("body")))
        with patch(CALL, side_effect=_fake_np()):
            self.picking.send_to_shipper()
        self.assertEqual((self.picking.np_state, self.picking.carrier_tracking_ref), ("created", "20450000000001"))

