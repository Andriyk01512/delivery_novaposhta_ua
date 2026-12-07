"""'Own box': own boxes (no carrier), dimensions in cm typed or taken from the box, the seat that goes
to Nova Poshta, boxes by packaging kind and data mode, the seat block and the volumetric hint."""
from unittest.mock import patch

from odoo.tests import Form, tagged

from .common import NpOrderCase

CALL = "odoo.addons.delivery_novaposhta_ua.models.np_api_client.NpApiClient.call"


@tagged("post_install", "-at_install")
class TestNpOwnBox(NpOrderCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._np_default_box(cls.box)
        Package = cls.env["stock.package.type"]
        cls.np_box = Package.create({
            "name": "NP box", "package_carrier_type": "novaposhta", "np_pack_ref": "pk-t",
            "packaging_length": 400, "width": 300, "height": 200})
        cls.np_box_prod = Package.create({
            "name": "NP box prod", "package_carrier_type": "novaposhta", "np_pack_ref": "pk-p",
            "np_prod_environment": True, "packaging_length": 400, "width": 300, "height": 200})

    def _form(self, order=None):
        return Form(self.env["choose.delivery.carrier"].with_context(
            default_order_id=(order or self._order()).id, default_carrier_id=self.carrier.id))

    # ---- dimensions and volume ----

    def test_box_fills_dimensions_and_they_stay_editable(self):
        form = self._form()
        form.np_packaging_kind = "own"
        form.np_package_type_id = self.box           # 300 x 200 x 100 mm
        self.assertEqual((form.np_length_cm, form.np_width_cm, form.np_height_cm), (30.0, 20.0, 10.0))
        self.assertAlmostEqual(form.np_box_weight, 0.3)
        self.assertAlmostEqual(form.np_volume, 0.006)
        form.np_height_cm = 15                         # corrected by hand
        self.assertAlmostEqual(form.np_volume, 0.009)
        form.np_box_weight = 0.5
        self.assertAlmostEqual(form.np_total_weight, 4.3 + 0.5)

    def test_manual_dimensions_without_box(self):
        form = self._form()
        form.np_package_type_id = self.env["stock.package.type"]
        form.np_length_cm, form.np_width_cm, form.np_height_cm = 30, 20, 15
        form.np_box_weight = 0.1
        self.assertAlmostEqual(form.np_volume, 0.009)
        self.assertAlmostEqual(form.np_total_weight, 4.4)
        order = self._order()
        wiz = Form(self.env["choose.delivery.carrier"].with_context(
            default_order_id=order.id, default_carrier_id=self.carrier.id))
        wiz.np_package_type_id = self.env["stock.package.type"]
        wiz.np_length_cm, wiz.np_width_cm, wiz.np_height_cm = 30, 20, 15
        wiz.np_box_weight = 0.1
        wiz.np_city_id = self.city
        wiz.np_warehouse_id = self.branch
        wiz.np_recipient_last_name, wiz.np_recipient_first_name = "Шевченко", "Тарас"
        wiz.np_recipient_phone = "0671234567"
        record = wiz.save()
        record._np_save_to_order()
        self.assertEqual((order.np_length_cm, order.np_width_cm, order.np_height_cm), (30.0, 20.0, 15.0))
        values = order._np_rate_values()
        self.assertEqual(values["dims_cm"], [30.0, 20.0, 15.0])
        self.assertAlmostEqual(values["volume_m3"], 0.009)
        seat = self.carrier._np_seat(values, "Parcel", values["weight_kg"])
        self.assertEqual((seat["volumetricLength"], seat["volumetricWidth"], seat["volumetricHeight"]),
                         ("30", "20", "15"))
        self.assertEqual(seat["volumetricVolume"], "0.009000")
        self.assertEqual(seat["weight"], "4.400")
        self.assertNotIn("packRef", seat)

    def test_dimensions_in_feet_database_are_stored_in_cm(self):
        self.env["ir.config_parameter"].sudo().set_param("product.volume_in_cubic_feet", "1")
        order = self._order()
        order.np_package_type_id = self.env["stock.package.type"].create(
            {"name": "Feet box", "packaging_length": 1.0, "width": 0.5, "height": 0.25})
        self.assertEqual(order._np_box_dims_cm(), [30.48, 15.24, 7.62])

    def test_nova_poshta_packaging_always_uses_the_box(self):
        order = self._order()
        order.write({"np_packaging_kind": "np", "np_package_type_id": self.np_box.id,
                     "np_length_cm": 1, "np_width_cm": 1, "np_height_cm": 1})
        values = order._np_rate_values()
        self.assertEqual(values["dims_cm"], [40.0, 30.0, 20.0])
        self.assertEqual(values["pack_ref"], "pk-t")

    def test_old_order_without_dimensions_uses_its_box(self):
        order = self._order()
        order.write({"np_packaging_kind": "own", "np_package_type_id": self.box.id, "np_volume": 0.006})
        self.assertEqual(order._np_rate_values()["dims_cm"], [30.0, 20.0, 10.0])

    def test_reopened_window_keeps_manual_dimensions(self):
        order = self._order()
        order.write({"carrier_id": self.carrier.id, "np_city_id": self.city.id, "np_packaging_kind": "own",
                     "np_length_cm": 31, "np_width_cm": 21, "np_height_cm": 11, "np_box_weight": 0.2,
                     "np_total_weight": 4.5, "np_goods_weight": 4.3, "np_volume": 0.007161})
        form = self._form(order)
        self.assertEqual((form.np_length_cm, form.np_width_cm, form.np_height_cm), (31.0, 21.0, 11.0))
        self.assertAlmostEqual(form.np_box_weight, 0.2)

    # ---- boxes by kind and by data mode ----

    def test_own_list_has_only_own_boxes(self):
        wiz = self.env["choose.delivery.carrier"].new({"carrier_id": self.carrier.id})
        self.assertTrue(wiz._np_package_fits(self.box, "own"))
        self.assertFalse(wiz._np_package_fits(self.np_box, "own"))
        self.assertTrue(wiz._np_package_fits(self.np_box, "np"))
        self.assertFalse(wiz._np_package_fits(self.box, "np"))

    def test_other_data_mode_box_is_not_offered(self):
        domain = [("package_carrier_type", "in", ["novaposhta"]), ("np_prod_environment", "in", [False])]
        found = self.env["stock.package.type"].search(domain)
        self.assertIn(self.np_box, found)
        self.assertNotIn(self.np_box_prod, found)
        wiz = self.env["choose.delivery.carrier"].new({"carrier_id": self.carrier.id})
        self.assertFalse(wiz._np_package_fits(self.np_box_prod, "np"))   # test carrier, production box
        self.carrier.prod_environment = True
        wiz = self.env["choose.delivery.carrier"].new({"carrier_id": self.carrier.id})
        self.assertTrue(wiz._np_package_fits(self.np_box_prod, "np"))
        self.assertFalse(wiz._np_package_fits(self.np_box, "np"))

    def test_product_box_of_other_data_mode_is_ignored(self):
        (self.heavy | self.light).product_tmpl_id.np_default_package_id = self.np_box_prod
        form = self._form()
        self.assertNotEqual(form.np_package_type_id, self.np_box_prod)
        self.assertEqual(form.np_pack_status, "ok")

    def test_switching_the_kind_suggests_a_box_of_that_kind_only(self):
        form = self._form()
        self.assertEqual(form.np_package_type_id, self.box)       # the box of the products
        self.assertEqual(form.np_packaging_kind, "own")
        form.np_packaging_kind = "np"
        box = form.np_package_type_id
        self.assertEqual(box.package_carrier_type, "novaposhta")
        self.assertFalse(box.np_prod_environment)
        form.np_packaging_kind = "own"
        self.assertEqual(form.np_package_type_id, self.box)

    def test_kind_without_fitting_box_gives_an_empty_field(self):
        # 3 m long: no box fits; the manager chooses an own box and then switches to Nova Poshta
        self.heavy.product_tmpl_id.np_item_length_cm = 300
        form = self._form()
        self.assertFalse(form.np_package_type_id)
        form.np_package_type_id = self.box
        form.np_packaging_kind = "np"
        self.assertFalse(form.np_package_type_id)
        self.assertEqual((form.np_length_cm, form.np_width_cm, form.np_height_cm), (0.0, 0.0, 0.0))

    def test_product_box_field_accepts_both_kinds(self):
        template = self.heavy.product_tmpl_id
        for box in (self.box, self.np_box):
            template.np_default_package_id = box
            self.assertEqual(template.np_default_package_id, box)
        label = self.np_box.with_context(np_box_label=True).display_name
        self.assertIn("NP box ·", label)
        self.assertEqual(self.box.with_context(np_box_label=True).display_name, "Box 30x20x10")

    def test_no_own_boxes_hint_flag(self):
        wiz = self.env["choose.delivery.carrier"].new({"carrier_id": self.carrier.id})
        wiz._compute_np_no_own_boxes()
        self.assertFalse(wiz.np_no_own_boxes)
        self.env["stock.package.type"].search([("package_carrier_type", "in", ("none", False))]).unlink()
        wiz._compute_np_no_own_boxes()
        self.assertTrue(wiz.np_no_own_boxes)

    def test_loading_nova_poshta_packages_does_not_touch_own_boxes(self):
        before = (self.box.name, self.box.packaging_length, self.box.base_weight, self.box.package_carrier_type)
        packs = [{"Ref": "pk-t", "Description": "NP box renamed", "Length": "0.4", "Width": "0.3", "Height": "0.2"},
                 {"Ref": "pk-new", "Description": "New", "Length": "170", "Width": "120", "Height": "98"}]
        with patch(CALL, return_value=packs):
            self.carrier.action_np_load_packages()
        self.assertTrue(self.box.exists())
        self.assertTrue(self.box.active if "active" in self.box._fields else True)
        after = (self.box.name, self.box.packaging_length, self.box.base_weight, self.box.package_carrier_type)
        self.assertEqual(before, after)
        self.assertEqual(self.np_box.name, "NP box renamed")

    # ---- seat block and volumetric hint ----

    def test_seat_block_and_hint(self):
        form = self._form()
        form.np_goods_weight = 0.15
        form.np_package_type_id = self.box
        form.np_box_weight = 0.05
        self.assertAlmostEqual(form.np_seat_weight, 0.2)
        self.assertEqual(form.np_seat_count, 1)
        self.assertIn("30.0 x 20.0 x 10.0 cm" if "30.0" in (form.np_seat_dims or "") else "30 x 20 x 10 cm",
                      form.np_seat_dims)
        # 30 x 20 x 10 / 4000 = 1.5 kg is above 0.2 kg
        self.assertIn("1.50", form.np_volumetric_hint)
        self.assertIn("0.20", form.np_volumetric_hint)

    def test_hint_numbers_in_the_language_of_the_user(self):
        """The numbers of the hint use the decimal comma of Ukrainian, like the rest of the window."""
        self.env["res.lang"]._activate_lang("uk_UA")
        env = self.env(context=dict(self.env.context, lang="uk_UA"))
        form = Form(env["choose.delivery.carrier"].with_context(
            default_order_id=self._order().id, default_carrier_id=self.carrier.id))
        form.np_goods_weight = 0.15
        form.np_package_type_id = self.box
        form.np_box_weight = 0.05
        hint = form.np_volumetric_hint.replace("\xa0", " ")
        self.assertIn("фактична вага 0,20 кг", hint)
        self.assertIn("об'ємна 1,50 кг", hint)

    def test_no_hint_when_actual_weight_is_bigger(self):
        form = self._form()
        form.np_package_type_id = self.box              # 4.6 kg against 1.5 kg
        self.assertFalse(form.np_volumetric_hint)

    def test_volumetric_weight_formula(self):
        from odoo.addons.delivery_novaposhta_ua.models import np_utils
        seat = {"volumetricLength": "30", "volumetricWidth": "20", "volumetricHeight": "10"}
        self.assertEqual(np_utils.volumetric_weight_kg(seat), 1.5)
        self.assertEqual(np_utils.volumetric_weight_kg({"volumetricVolume": "0.006"}), 1.5)
        self.assertEqual(np_utils.volumetric_weight_kg({"weight": "1"}), 0.0)

    # ---- parcel locker limits on typed dimensions ----

    def test_postomat_limits_apply_to_typed_dimensions(self):
        locker = self.env["np.warehouse"].create({
            "ref": "wh-p9", "name": "Поштомат Нова Пошта №9", "city_id": self.city.id, "kind": "postomat"})
        order = self._order()
        order.write({
            "carrier_id": self.carrier.id, "np_delivery_kind": "postomat", "np_city_id": self.city.id,
            "np_warehouse_id": locker.id, "np_cargo_type": "Parcel", "np_declared_value": 100,
            "np_total_weight": 5, "np_packaging_kind": "own",
            "np_length_cm": 70, "np_width_cm": 30, "np_height_cm": 20})
        self.assertIn("bigger than a parcel locker", "\n".join(order._np_postomat_warnings()))
        order.write({"np_length_cm": 60, "np_width_cm": 40, "np_height_cm": 30})
        self.assertEqual(order._np_postomat_warnings(), [])

    # ---- migration ----
