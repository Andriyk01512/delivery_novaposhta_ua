"""Product dimensions and the 'goods may not fit the box' hint of the "Add shipping method" window."""
from odoo.exceptions import ValidationError
from odoo.tests import Form, tagged

from .common import NpOrderCase


@tagged("post_install", "-at_install")
class TestNpItemFit(NpOrderCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._np_default_box(cls.box)     # 30 x 20 x 10 cm = 6000 cm3
        Product = cls.env["product.product"]
        cls.cube = Product.create({
            "name": "Cube", "type": "consu", "np_item_length_cm": 10, "np_item_width_cm": 10,
            "np_item_height_cm": 10})                   # 1000 cm3
        cls.service = Product.create({
            "name": "Service", "type": "service", "np_item_length_cm": 100, "np_item_width_cm": 100,
            "np_item_height_cm": 100})
        cls.plain = Product.create({"name": "Plain", "type": "consu"})

    def _order_of(self, *lines):
        return self.env["sale.order"].create({
            "partner_id": self.partner.id,
            "order_line": [(0, 0, {"product_id": p.id, "product_uom_qty": q}) for p, q in lines]})

    def _wizard(self, order, **vals):
        """The window with the box 30 x 20 x 10 cm chosen (whatever the automatic packing suggests)."""
        vals = dict({"np_packaging_kind": "own", "np_package_type_id": self.box.id}, **vals)
        wiz = self.env["choose.delivery.carrier"].with_context(
            default_order_id=order.id, default_carrier_id=self.carrier.id).create(vals)
        return wiz

    def _form(self, order):
        # no box for the automatic packing (these goods would be split into places): the box is chosen here
        self.env["stock.package.type"].search([]).np_autopack = False
        return Form(self.env["choose.delivery.carrier"].with_context(
            default_order_id=order.id, default_carrier_id=self.carrier.id))

    # ---- product fields ----

    def test_item_volume_label(self):
        tmpl = self.env["product.template"].create(
            {"name": "T", "np_item_length_cm": 10, "np_item_width_cm": 15, "np_item_height_cm": 6})
        self.assertAlmostEqual(tmpl.np_item_volume_m3, 0.0009, places=6)

    def test_negative_dimension_is_refused_zero_is_unknown(self):
        with self.assertRaises(ValidationError):
            self.cube.product_tmpl_id.np_item_length_cm = -1
        self.assertIsNone(self.plain.product_tmpl_id._np_item_dims_cm())
        self.plain.np_item_length_cm = 5                # only one of three: unknown
        self.assertIsNone(self.plain.product_tmpl_id._np_item_dims_cm())
        self.assertEqual(self.cube.product_tmpl_id._np_item_dims_cm(), (10, 10, 10))

    def test_variants_share_the_dimensions_of_the_template(self):
        attr = self.env["product.attribute"].create({
            "name": "Size", "value_ids": [(0, 0, {"name": "S"}), (0, 0, {"name": "M"})]})
        tmpl = self.env["product.template"].create({
            "name": "Shirt", "type": "consu", "np_item_length_cm": 4, "np_item_width_cm": 3,
            "np_item_height_cm": 2,
            "attribute_line_ids": [(0, 0, {"attribute_id": attr.id, "value_ids": [(6, 0, attr.value_ids.ids)]})]})
        self.assertEqual(len(tmpl.product_variant_ids), 2)
        for variant in tmpl.product_variant_ids:
            self.assertEqual(variant.product_tmpl_id._np_item_dims_cm(), (4, 3, 2))

    # ---- the hint ----

    def test_hint_when_goods_are_bigger_than_the_box_and_it_goes_away(self):
        order = self._order_of((self.cube, 7))          # 7000 cm3 > 6000 cm3
        form = self._form(order)
        form.np_packaging_kind = "own"
        form.np_package_type_id = self.box              # the window opens with the box chosen
        self.assertIn("7", form.np_fit_warning)
        self.assertIn("6", form.np_fit_warning)
        self.assertNotIn(".", form.np_fit_warning.split("≈")[1].split("cm³ of")[0].strip())
        form.np_height_cm = 20                          # bigger box: 12000 cm3
        self.assertFalse(form.np_fit_warning)
        form.np_height_cm = 10
        self.assertTrue(form.np_fit_warning)

    def test_hint_is_there_when_the_window_opens_with_the_box_chosen(self):
        order = self._order_of((self.cube, 7))
        wiz = self._wizard(order)
        self.assertEqual((wiz.np_length_cm, wiz.np_width_cm, wiz.np_height_cm), (30, 20, 10))
        self.assertTrue(wiz.np_fit_warning)

    def test_no_hint_when_goods_fit(self):
        self.assertFalse(self._wizard(self._order_of((self.cube, 6))).np_fit_warning)

    def test_services_delivery_and_notes_are_ignored(self):
        order = self._order_of((self.cube, 1), (self.service, 5))
        order.order_line.create({"order_id": order.id, "display_type": "line_note", "name": "note"})
        self.assertFalse(self._wizard(order).np_fit_warning)
        order.order_line.create({"order_id": order.id, "product_id": self.carrier.product_id.id,
                                 "is_delivery": True, "product_uom_qty": 10})
        self.assertFalse(self._wizard(order).np_fit_warning)

    def test_no_dimensions_anywhere_no_hint(self):
        self.assertFalse(self._wizard(self._order_of((self.plain, 100))).np_fit_warning)

    def test_partial_dimensions_are_unknown_and_do_not_count(self):
        self.plain.np_item_length_cm = 100              # not all three: the item is skipped
        self.assertFalse(self._wizard(self._order_of((self.plain, 5))).np_fit_warning)

    def test_partly_known_goods_are_marked(self):
        wiz = self._wizard(self._order_of((self.cube, 7), (self.plain, 1)))
        self.assertIn("1 of 2", wiz.np_fit_warning)
        self.assertFalse(self._wizard(self._order_of((self.cube, 1), (self.plain, 1))).np_fit_warning)

    def test_quantity_counts_in_the_unit_of_the_product(self):
        dozen = self.env.ref("uom.product_uom_dozen")
        order = self.env["sale.order"].create({
            "partner_id": self.partner.id,
            "order_line": [(0, 0, {"product_id": self.cube.id, "product_uom_qty": 1,
                                   "product_uom_id": dozen.id})]})   # 12 cubes = 12000 cm3
        self.assertEqual(order.order_line.product_qty, 12)
        self.assertIn("12", self._wizard(order).np_fit_warning)

    def test_box_without_dimensions_or_documents_no_hint(self):
        order = self._order_of((self.cube, 50))
        wiz = self._wizard(order)
        self.assertTrue(wiz.np_fit_warning)
        wiz.np_height_cm = 0
        self.assertFalse(wiz.np_fit_warning)
        wiz.np_height_cm = 10
        wiz.np_cargo_type = "Documents"
        self.assertFalse(wiz.np_fit_warning)

    def test_nova_poshta_box_is_checked_too(self):
        np_box = self.env["stock.package.type"].create({
            "name": "NP small", "package_carrier_type": "novaposhta", "np_pack_ref": "pk-s",
            "packaging_length": 200, "width": 100, "height": 100})   # 2000 cm3
        order = self._order_of((self.cube, 3))
        form = self._form(order)
        form.np_packaging_kind = "np"
        form.np_package_type_id = np_box
        self.assertTrue(form.np_fit_warning)

    def test_hint_does_not_block_the_buttons(self):
        order = self._order_of((self.cube, 7))
        wiz = self._wizard(order)
        self.assertTrue(wiz.np_fit_warning)
        wiz.np_city_id = self.city
        wiz.np_warehouse_id = self.branch
        wiz.np_recipient_last_name, wiz.np_recipient_first_name = "Шевченко", "Тарас"
        wiz.np_recipient_phone = "+380671234567"
        # No exception from the hint itself; the standard checks of the window are unchanged.
        # Two lines: the volume (7000 > 6000 cm3) and the rows (6 cubes of 10 cm fit, 7 ordered).
        self.assertEqual(wiz._np_fit_warning().count("\n"), 1)

    # ---- the biggest side ----

    def test_long_item_does_not_fit_although_volumes_match(self):
        stick = self.env["product.product"].create({
            "name": "Stick", "type": "consu", "np_item_length_cm": 40, "np_item_width_cm": 5,
            "np_item_height_cm": 5})                    # 1000 cm3, longer than 30 cm
        text = self._wizard(self._order_of((stick, 1))).np_fit_warning
        self.assertIn("Stick", text)
        self.assertNotIn("≈", text)                     # the volume is fine

    def test_turning_the_item_is_allowed(self):
        slab = self.env["product.product"].create({
            "name": "Slab", "type": "consu", "np_item_length_cm": 10, "np_item_width_cm": 30,
            "np_item_height_cm": 20})                   # fits 30 x 20 x 10 turned
        self.assertFalse(self._wizard(self._order_of((slab, 1))).np_fit_warning)

    # ---- rows (the same check as the automatic packing) ----

    def _coaster(self):
        return self.env["product.product"].create({
            "name": "Coaster", "type": "consu", "np_item_length_cm": 10, "np_item_width_cm": 12,
            "np_item_height_cm": 6})                    # 720 cm3

    def _box_wizard(self, order, dims):
        wiz = self._wizard(order)
        wiz.np_length_cm, wiz.np_width_cm, wiz.np_height_cm = dims
        return wiz

    def test_rows_four_coasters_in_a_standard_1kg_box(self):
        # 2880 of 3998.4 cm3 (72 %) and every coaster fits, but only 2 fit in rows (9.8 cm high)
        wiz = self._box_wizard(self._order_of((self._coaster(), 4)), (24, 17, 9.8))
        text = wiz.np_fit_warning
        self.assertEqual(text, "Product “Coaster”: by the calculation in rows the box holds 2 pcs, "
                               "the order has 4 pcs.")

    def test_rows_three_coasters_fit(self):
        self.assertFalse(self._box_wizard(self._order_of((self._coaster(), 3)), (20, 15, 10)).np_fit_warning)

    def test_rows_equal_products_of_two_lines_are_added_up(self):
        coaster = self._coaster()
        wiz = self._box_wizard(self._order_of((coaster, 2), (coaster, 2)), (24, 17, 9.8))
        self.assertIn("holds 2 pcs, the order has 4 pcs", wiz.np_fit_warning)
        wiz = self._box_wizard(self._order_of((coaster, 1), (coaster, 1)), (24, 17, 9.8))
        self.assertFalse(wiz.np_fit_warning)

    def test_rows_volume_hint_is_kept(self):
        text = self._wizard(self._order_of((self.cube, 7))).np_fit_warning
        self.assertIn("≈ 7,000 cm³", text.replace("\xa0", ","))
        self.assertIn("holds 6 pcs, the order has 7 pcs", text)

    def test_rows_no_double_message_when_the_item_does_not_fit_at_all(self):
        stick = self.env["product.product"].create({
            "name": "Stick", "type": "consu", "np_item_length_cm": 40, "np_item_width_cm": 5,
            "np_item_height_cm": 5})
        text = self._wizard(self._order_of((stick, 2))).np_fit_warning
        self.assertIn("will not fit the box", text)
        self.assertNotIn("in rows", text)
        self.assertEqual(text.count("\n"), 0)

    def test_rows_hint_is_in_ukrainian(self):
        self.env["res.lang"]._activate_lang("uk_UA")
        order = self._order_of((self._coaster(), 4))
        wiz = self.env["choose.delivery.carrier"].with_context(
            lang="uk_UA", default_order_id=order.id, default_carrier_id=self.carrier.id).create(
            {"np_packaging_kind": "own", "np_package_type_id": self.box.id})
        wiz.np_length_cm, wiz.np_width_cm, wiz.np_height_cm = 24, 17, 9.8
        self.assertEqual(wiz.np_fit_warning, "Товар «Coaster»: за розрахунком рядами у коробку вміщається "
                                             "2 шт., у замовленні 4 шт.")

    # ---- language ----

    def test_hint_is_in_ukrainian_for_uk_ua(self):
        stick = self.env["product.product"].create({
            "name": "Підстаканник", "type": "consu", "np_item_length_cm": 40, "np_item_width_cm": 5,
            "np_item_height_cm": 5})
        self.env["res.lang"]._activate_lang("uk_UA")
        order = self._order_of((stick, 8), (self.plain, 1))      # too long, too big, not all known
        wiz = self.env["choose.delivery.carrier"].with_context(
            lang="uk_UA", default_order_id=order.id, default_carrier_id=self.carrier.id).create(
            {"np_packaging_kind": "own", "np_package_type_id": self.box.id})
        text = wiz.np_fit_warning
        self.assertTrue(text)
        for english in ("is bigger", "the box", "will not fit", "Goods may", "Checked not", " cm"):
            self.assertNotIn(english, text)
        self.assertIn("Товар «Підстаканник» (40,0 × 5,0 × 5,0 см) не влізе в коробку 30,0 × 20,0 × 10,0 см", text)
        self.assertIn("Перевірено не по всіх товарах (1 з 2)", text)
        self.assertIn("Товари можуть не поміститись у коробку", text)
