"""Rules of a parcel locker (Nova Poshta API docs): warnings in the window."""
from unittest.mock import patch

from odoo.exceptions import UserError
from odoo.tests import Form, tagged

from .common import NpOrderCase
from .test_ttn import NpWaybillCase, _fake_np


@tagged("post_install", "-at_install")
class TestNpPostomatWarnings(NpOrderCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.locker = cls.env["np.warehouse"].create({
            "ref": "wh-p1", "name": "Поштомат Нова Пошта №5", "city_id": cls.city.id, "kind": "postomat"})
        cls.big_box = cls.env["stock.package.type"].create({
            "name": "Box 70x30x20", "packaging_length": 700, "width": 300, "height": 200, "base_weight": 0.3})
        cls._np_default_box(cls.box)

    def _order_for(self, kind="postomat", warehouse=None, **vals):
        order = self._order()
        order.write(dict({
            "carrier_id": self.carrier.id, "np_delivery_kind": kind, "np_city_id": self.city.id,
            "np_warehouse_id": (warehouse or self.locker).id, "np_cargo_type": "Parcel",
            "np_declared_value": 1000, "np_total_weight": 5, "np_package_type_id": self.box.id,
        }, **vals))
        return order

    def _texts(self, order):
        return "\n".join(order._np_postomat_warnings())

    def test_fitting_parcel_has_no_warning(self):
        self.assertEqual(self._order_for()._np_postomat_warnings(), [])

    def test_branch_has_no_parcel_locker_warnings(self):
        order = self._order_for("warehouse", self.branch, np_declared_value=100000, np_total_weight=25,
                                np_package_type_id=self.big_box.id, np_cargo_type="Pallet")
        self.assertEqual(order._np_postomat_warnings(), [])

    def test_address_has_no_parcel_locker_warnings(self):
        order = self._order_for("address", np_declared_value=100000)
        self.assertEqual(order._np_postomat_warnings(), [])

    def test_cargo_type(self):
        self.assertIn("'Parcel' and 'Documents'", self._texts(self._order_for(np_cargo_type="Pallet")))
        self.assertEqual(self._order_for(np_cargo_type="Documents", np_total_weight=0.5)
                         ._np_postomat_warnings(), [])

    def test_declared_value_limit(self):
        self.assertEqual(self._order_for(np_declared_value=29000)._np_postomat_warnings(), [])
        self.assertIn("29000", self._texts(self._order_for(np_declared_value=29001)))

    def test_declared_value_limit_of_the_branch_is_lower(self):
        self.locker.max_declared_cost = 5000
        self.assertIn("5000", self._texts(self._order_for(np_declared_value=6000)))
        self.assertEqual(self._order_for(np_declared_value=5000)._np_postomat_warnings(), [])

    def test_weight_limit(self):
        self.assertEqual(self._order_for(np_total_weight=20)._np_postomat_warnings(), [])
        self.assertIn("20 kg", self._texts(self._order_for(np_total_weight=20.5)))

    def test_dimensions_limit(self):
        self.assertIn("60 x 40 x 30", self._texts(self._order_for(np_package_type_id=self.big_box.id)))

    def test_documents_have_no_dimension_check(self):
        order = self._order_for(np_cargo_type="Documents", np_total_weight=0.5,
                                np_package_type_id=self.big_box.id)
        self.assertEqual(order._np_postomat_warnings(), [])

    def test_old_order_with_locker_under_branch_kind_gets_the_warnings(self):
        order = self._order_for("warehouse", np_declared_value=40000)
        self.assertIn("29000", self._texts(order))

    def test_warning_is_shown_in_the_window_and_changes_with_the_kind(self):
        form = Form(self.env["choose.delivery.carrier"].with_context(
            default_order_id=self._order().id, default_carrier_id=self.carrier.id))
        form.np_city_id = self.city
        form.np_delivery_kind = "postomat"
        form.np_warehouse_id = self.locker
        form.np_declared_value = 30000
        self.assertIn("29000", form.np_cargo_warning)
        form.np_declared_value = 1000
        self.assertFalse(form.np_cargo_warning or "")


CALL = "odoo.addons.delivery_novaposhta_ua.models.np_api_client.NpApiClient.call"


@tagged("post_install", "-at_install")
class TestNpPostomatWaybill(NpWaybillCase):
    """Waybill to a parcel locker: payload by the NP documentation, rules block before any NP call."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.locker = cls.env["np.warehouse"].create({
            "ref": "wh-p1", "name": "Поштомат Нова Пошта №5", "city_id": cls.city.id, "kind": "postomat"})
        cls.big_box = cls.env["stock.package.type"].create({
            "name": "Box 70x30x20", "packaging_length": 700, "width": 300, "height": 200, "base_weight": 0.3})

    def _picking(self, kind="postomat", warehouse=None, **vals):
        order = self._confirmed_order()
        order.write(dict({
            "np_delivery_kind": kind, "np_warehouse_id": (warehouse or self.locker).id,
            "np_cargo_type": "Parcel", "np_declared_value": 1000, "np_total_weight": 4.6,
            "np_packaging_kind": "own", "np_package_type_id": self.box.id, "np_volume": 0.006,
        }, **vals))
        return order.picking_ids

    def _send(self, picking):
        with patch(CALL, side_effect=_fake_np()) as call:
            result = self.carrier._np_send_one(picking)
        return result, call

    def _refused(self, picking):
        with patch(CALL, side_effect=_fake_np()) as call, self.assertRaises(UserError) as ctx:
            self.carrier._np_send_one(picking)
        call.assert_not_called()       # nothing is created in NP, not even the recipient
        return str(ctx.exception.args[0])

    def test_payload_of_a_parcel_locker(self):
        _result, call = self._send(self._picking())
        props = call.call_args_list[-1].args[3]
        self.assertEqual(props["RecipientAddress"], "wh-p1")
        self.assertEqual(props["ServiceType"], "WarehouseWarehouse")
        self.assertEqual(props["CargoType"], "Parcel")
        self.assertEqual(props["SeatsAmount"], "1")
        self.assertEqual(props["Cost"], "1000")
        self.assertEqual(len(props["OptionsSeat"]), 1)
        seat = props["OptionsSeat"][0]
        self.assertEqual((seat["volumetricLength"], seat["volumetricWidth"], seat["volumetricHeight"]),
                         ("30", "20", "10"))
        self.assertEqual(seat["weight"], "4.600")
        self.assertIn("volumetricVolume", seat)

    def test_documents_to_a_parcel_locker(self):
        picking = self._picking(np_cargo_type="Documents", np_total_weight=0.5, np_packaging_kind="own",
                                np_package_type_id=False, np_volume=0)
        _result, call = self._send(picking)
        props = call.call_args_list[-1].args[3]
        self.assertEqual(props["CargoType"], "Documents")
        self.assertEqual(len(props["OptionsSeat"]), 1)

    def test_branch_payload_is_not_changed(self):
        picking = self._picking("warehouse", self.branch)
        _result, call = self._send(picking)
        props = call.call_args_list[-1].args[3]
        self.assertEqual(props["RecipientAddress"], "wh-1")
        self.assertEqual(props["ServiceType"], "WarehouseWarehouse")

    def test_old_order_with_locker_under_branch_kind_is_sent_as_before(self):
        _result, call = self._send(self._picking("warehouse"))
        self.assertEqual(call.call_args_list[-1].args[3]["RecipientAddress"], "wh-p1")

    def test_refused_cargo_type(self):
        self.assertIn("'Parcel' and 'Documents'", self._refused(self._picking(np_cargo_type="Pallet")))

    def test_refused_cost_above_29000(self):
        self.assertIn("29000", self._refused(self._picking(np_declared_value=29001)))

    def test_refused_weight_above_20_kg(self):
        self.assertIn("20 kg", self._refused(self._picking(np_total_weight=20.5)))

    def test_refused_box_too_big(self):
        text = self._refused(self._picking(np_package_type_id=self.big_box.id))
        self.assertIn("60 x 40 x 30", text)

    def test_refused_parcel_without_dimensions(self):
        no_dims = self.env["stock.package.type"].create({"name": "No dims", "base_weight": 0.1})
        text = self._refused(self._picking(np_package_type_id=no_dims.id))
        self.assertIn("dimensions", text)

    def test_refused_branch_that_np_forbids(self):
        self.branch.deny_to_select = True
        self.assertIn("does not allow", self._refused(self._picking("warehouse", self.branch)))

    def test_branch_rules_do_not_apply_to_a_branch(self):
        picking = self._picking("warehouse", self.branch, np_cargo_type="Pallet", np_declared_value=100000,
                                np_total_weight=25, np_package_type_id=self.big_box.id)
        self.assertEqual(picking.sale_id._np_send_blockers(), [])
