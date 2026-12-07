from datetime import timedelta

from odoo import fields
from odoo.exceptions import UserError
from odoo.tests import Form, tagged

from .common import NpOrderCase


@tagged("post_install", "-at_install")
class TestNpDeliveryWizard(NpOrderCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._np_default_box(cls.box)

    def _form(self, order, carrier):
        return Form(self.env["choose.delivery.carrier"].with_context(
            default_order_id=order.id, default_carrier_id=carrier.id))

    def _fill(self, form):
        form.np_city_id = self.city
        form.np_warehouse_id = self.branch
        form.np_recipient_last_name = "Шевченко"
        form.np_recipient_first_name = "Тарас"
        form.np_recipient_phone = "0671234567"   # the partner's phone is not used

    def test_other_carrier_unchanged(self):
        order = self._order()
        form = self._form(order, self.fixed_carrier)
        self.assertFalse(form.np_delivery_kind)
        self.assertFalse(form.np_recipient_phone)
        self.assertFalse(form.np_goods_weight)
        form.save().button_confirm()
        self.assertEqual(order.carrier_id, self.fixed_carrier)
        self.assertFalse(order._np_has_data())
        self.assertFalse(order.np_delivery_kind)

    def test_defaults_for_novaposhta(self):
        order = self._order()
        form = self._form(order, self.carrier)
        self.assertEqual(form.np_delivery_kind, "warehouse")
        # Nothing saved for the customer: only the '+38' prefix and no name (the partner's are never used).
        self.assertEqual(form.np_recipient_phone, "+38")
        self.assertFalse(form.np_recipient_last_name)
        self.assertFalse(form.np_recipient_last_name)
        self.assertFalse(form.np_recipient_first_name)
        self.assertEqual(form.np_package_type_id, self.box)
        self.assertEqual(form.np_packaging_kind, "own")
        self.assertAlmostEqual(form.np_goods_weight, 4.3)
        self.assertAlmostEqual(form.np_box_weight, 0.3)
        self.assertAlmostEqual(form.np_total_weight, 4.6)
        self.assertAlmostEqual(form.np_volume, 0.006)

    def test_waybill_block_defaults_and_saved_before_waybill_exists(self):
        order = self._order()
        form = self._form(order, self.carrier)
        # no waybill yet: the block is there with defaults
        self.assertTrue(form.np_doc_description)
        self.assertEqual(form.np_doc_payment_method, self.carrier.np_payment_method)
        self.assertFalse(form.np_doc_send_date)
        self._fill(form)
        day = fields.Date.context_today(self.env.user) + timedelta(days=4)
        form.np_doc_description = "Phone case"
        form.np_doc_payment_method = "NonCash"
        form.np_doc_send_date = day
        form.save().button_confirm()
        self.assertEqual(order.np_doc_description, "Phone case")
        self.assertEqual(order.np_doc_payment_method, "NonCash")
        self.assertEqual(order.np_doc_send_date, day)
        again = self._form(order, self.carrier)
        self.assertEqual(again.np_doc_description, "Phone case")
        self.assertEqual(again.np_doc_payment_method, "NonCash")
        self.assertEqual(again.np_doc_send_date, day)

    def test_send_date_limit_on_add_and_rate(self):
        order = self._order()
        form = self._form(order, self.carrier)
        self._fill(form)
        today = fields.Date.context_today(self.env.user)
        form.np_doc_send_date = today + timedelta(days=7)
        wiz = form.save()
        for button in ("button_confirm", "update_price"):
            with self.assertRaises(UserError):
                getattr(wiz, button)()
        wiz.np_doc_send_date = today + timedelta(days=6)
        wiz._np_check_send_date()   # the last day is allowed
        wiz.np_doc_send_date = today - timedelta(days=1)
        with self.assertRaises(UserError):
            wiz.button_confirm()

    def test_manual_weight_edit_recomputes_total(self):
        form = self._form(self._order(), self.carrier)
        form.np_goods_weight = 10
        self.assertAlmostEqual(form.np_total_weight, 10.3)
        form.np_package_type_id = self.env["stock.package.type"]
        self.assertEqual(form.np_box_weight, 0)
        self.assertAlmostEqual(form.np_total_weight, 10.0)

    def test_values_saved_and_reloaded(self):
        order = self._order()
        form = self._form(order, self.carrier)
        self._fill(form)
        form.np_recipient_middle_name = "Григорович"
        form.np_total_weight = 4.9  # corrected by hand
        form.np_cod = True
        form.save().button_confirm()
        self.assertEqual(order.carrier_id, self.carrier)
        self.assertEqual(order.np_city_id, self.city)
        self.assertEqual(order.np_warehouse_id, self.branch)
        self.assertEqual(order.np_recipient_middle_name, "Григорович")
        self.assertAlmostEqual(order.np_total_weight, 4.9)
        self.assertTrue(order.np_cod)
        self.assertGreater(order.np_cod_amount, 0)

        again = self._form(order, self.carrier)
        self.assertEqual(again.np_city_id, self.city)
        self.assertEqual(again.np_warehouse_id, self.branch)
        self.assertEqual(again.np_recipient_last_name, "Шевченко")
        self.assertAlmostEqual(again.np_total_weight, 4.9)
        self.assertTrue(again.np_cod)

    def test_address_kind_clears_branch(self):
        order = self._order()
        form = self._form(order, self.carrier)
        self._fill(form)
        form.np_delivery_kind = "address"
        form.np_street_id = self.env["np.street"].create(
            {"ref": "st-1", "name": "Городоцька", "city_id": self.city.id})
        form.np_house = "10"
        form.save().button_confirm()
        self.assertEqual(order.np_delivery_kind, "address")
        self.assertFalse(order.np_warehouse_id)
        self.assertEqual(order.np_house, "10")

    def test_city_change_clears_branch(self):
        form = self._form(self._order(), self.carrier)
        self._fill(form)
        form.np_city_id = self.env["np.city"].create({"ref": "city-2", "name": "Київ"})
        self.assertFalse(form.np_warehouse_id)

    def _locker(self):
        return self.env["np.warehouse"].create({
            "ref": "wh-p1", "name": "Поштомат Нова Пошта №5", "city_id": self.city.id, "kind": "postomat"})

    def test_switching_kind_drops_a_branch_of_the_other_class(self):
        form = self._form(self._order(), self.carrier)
        self._fill(form)
        self.assertEqual(self.branch.kind, "branch")
        form.np_delivery_kind = "postomat"
        self.assertFalse(form.np_warehouse_id)

    def test_switching_kind_keeps_a_branch_of_the_same_class(self):
        locker = self._locker()
        form = self._form(self._order(), self.carrier)
        form.np_city_id = self.city
        form.np_delivery_kind = "postomat"
        form.np_warehouse_id = locker
        form.np_delivery_kind = "warehouse"
        self.assertFalse(form.np_warehouse_id)
        form.np_warehouse_id = self.branch
        form.np_delivery_kind = "warehouse"
        self.assertEqual(form.np_warehouse_id, self.branch)

    def test_old_order_with_locker_under_branch_kind_is_not_changed(self):
        # Saved before the class existed: kind "warehouse" and a parcel locker in the field
        order = self._order()
        order.write({"carrier_id": self.carrier.id, "np_delivery_kind": "warehouse",
                     "np_city_id": self.city.id, "np_warehouse_id": self._locker().id, "np_recipient_last_name": "Шевченко",
                     "np_recipient_first_name": "Тарас", "np_recipient_phone": "+380671234567",
                     "np_goods_weight": 1, "np_total_weight": 1})
        form = self._form(order, self.carrier)
        self.assertEqual(form.np_delivery_kind, "warehouse")
        self.assertEqual(form.np_warehouse_id.ref, "wh-p1")
        form.save().button_confirm()
        self.assertEqual(order.np_delivery_kind, "warehouse")
        self.assertEqual(order.np_warehouse_id.ref, "wh-p1")

    def test_missing_fields_raise(self):
        order = self._order()
        wizard = self.env["choose.delivery.carrier"].create(
            {"order_id": order.id, "carrier_id": self.carrier.id})
        with self.assertRaises(UserError):
            wizard.button_confirm()
        self.assertFalse(order.carrier_id)

    def test_weight_warning(self):
        form = self._form(self._order(), self.carrier)
        self._fill(form)
        self.assertFalse(form.np_weight_warning)
        form.np_goods_weight = 6  # branch accepts 5 kg per place
        self.assertTrue(form.np_weight_warning)

    # ---- default box from products ----

    def _box2(self, ref="pk-2"):
        return self.env["stock.package.type"].create({
            "name": "Box 50x40x30", "packaging_length": 500, "width": 400, "height": 300,
            "base_weight": 0.8, "package_carrier_type": "novaposhta", "np_pack_ref": ref,
        })

    def test_box_from_one_product(self):
        box2 = self._box2()
        self.heavy.product_tmpl_id.np_default_package_id = box2
        form = self._form(self._order(), self.carrier)
        self.assertEqual(form.np_package_type_id, box2)    # the biggest box of the products
        self.assertEqual(form.np_packaging_kind, "np")

    def test_box_of_a_product_without_box_does_not_matter(self):
        box2 = self._box2()
        self.heavy.product_tmpl_id.np_default_package_id = False
        self.light.product_tmpl_id.np_default_package_id = box2
        form = self._form(self._order(), self.carrier)
        self.assertEqual(form.np_package_type_id, box2)

    def test_no_product_box_gives_the_smallest_own_box(self):
        (self.heavy | self.light).product_tmpl_id.np_default_package_id = False
        form = self._form(self._order(), self.carrier)
        self.assertEqual(form.np_pack_status, "ok")
        self.assertEqual(form.np_packaging_kind, "own")
        self.assertTrue(form.np_package_type_id)

    def test_box_not_used_for_other_carrier(self):
        self.heavy.product_tmpl_id.np_default_package_id = self._box2()
        form = self._form(self._order(), self.fixed_carrier)
        self.assertFalse(form.np_package_type_id)

    def test_box_manual_change_kept(self):
        box2 = self._box2()
        other = self._box2("pk-3")
        other.name = "Box other"
        self.heavy.product_tmpl_id.np_default_package_id = box2
        order = self._order()
        form = self._form(order, self.carrier)
        self._fill(form)
        # the branch limits a place to 5 kg: the product box (0.8 kg) is too heavy, an own box is suggested;
        # an NP box is chosen with the packaging 'NP' (the box list of the window is filtered by it)
        form.np_packaging_kind = "np"
        form.np_package_type_id = other
        self.assertEqual(form.np_package_type_id, other)
        wiz = form.save()
        self.assertEqual(wiz.np_package_type_id, other)
        wiz.button_confirm()
        self.assertEqual(order.np_package_type_id, other)
        # reopening shows the saved box, not the product one
        form = self._form(order, self.carrier)
        self.assertEqual(form.np_package_type_id, other)
