"""The cargo type of the shipping window by the goods of the order (19.0.1.55.0, mockup 44): only goods count,
documents go with another type, one type / only documents / several types, tires and wheels with the kinds of
the goods (test mode: the same kind by Ref), the weight step of documents, the type is never changed on a
second opening (a hint when the goods changed), documents not named in the description beside other goods."""
from unittest.mock import patch

from odoo.tests import tagged

from .test_cargo import TestNpCargo
from .test_payers import PRICE
from .test_ttn import CALL, NpWaybillCase


@tagged("post_install", "-at_install")
class TestNpCargoByGoods(NpWaybillCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._np_default_box(cls.box)
        Kinds = cls.env["np.tires.wheels"]
        # the products keep production kinds; the delivery method of the tests is in the test mode
        cls.tyre = Kinds.create({"ref": "cg-1", "name": "Шина легкова R 15-17", "weight": 9.5, "kind": "Tires",
                                 "prod_environment": True})
        cls.wheel = Kinds.create({"ref": "cg-2", "name": "Диск легковий R 15-17", "weight": 8.0,
                                  "kind": "Wheels", "prod_environment": True})
        cls.test_tyre = Kinds.create({"ref": "cg-1", "name": "R16", "weight": 9.0, "kind": "Tires"})
        cls.test_wheel = Kinds.create({"ref": "cg-2", "name": "R16", "weight": 7.0, "kind": "Wheels"})
        Category = cls.env["product.category"]
        cls.dishes = Category.create({"name": "Посуд", "np_cargo_type": "Parcel"})
        cls.docs = Category.create({"name": "Документи", "np_cargo_type": "Documents"})
        cls.tires = Category.create({"name": "Шини легкові", "np_cargo_type": "TiresWheels",
                                     "np_tires_wheels_id": cls.tyre.id})
        cls.accessories = Category.create({"name": "Аксесуари"})   # no type: the delivery method decides
        Product = cls.env["product.product"]
        cls.cup = Product.create({"name": "Чашка 300 мл", "type": "consu", "weight": 0.3, "categ_id": cls.dishes.id})
        cls.plate = Product.create({"name": "Тарілка", "type": "consu", "weight": 0.5, "categ_id": cls.dishes.id})
        cls.tire = Product.create({"name": "Шина 205/55 R16", "type": "consu", "weight": 9.0,
                                   "categ_id": cls.tires.id})
        cls.rim = Product.create({"name": "Диск литий R16", "type": "consu", "weight": 7.0, "categ_id": cls.tires.id,
                                  "np_tires_wheels_id": cls.wheel.id})
        cls.mat = Product.create({"name": "Килимок автомобільний", "type": "consu", "weight": 1.0,
                                  "categ_id": cls.accessories.id})
        cls.contract = Product.create({"name": "Договір (оригінал)", "type": "consu", "weight": 0.2,
                                       "categ_id": cls.docs.id})
        cls.coupon = Product.create({"name": "Гарантійний талон", "type": "consu", "weight": 0.05,
                                     "categ_id": cls.docs.id})
        cls.service = Product.create({"name": "Монтаж", "type": "service", "np_cargo_type": "Pallet"})

    _fill = TestNpCargo._fill

    def _form(self, order):
        # an order with the delivery method: the core rates it on opening (no request goes out)
        with patch(CALL, return_value=PRICE):
            return TestNpCargo._form(self, order)
    _confirm = TestNpCargo._confirm

    def _goods(self, *lines, delivery=True):
        """An order of (product, quantity); a service line and the delivery line do not count."""
        vals = [(0, 0, {"product_id": product.id, "product_uom_qty": qty}) for product, qty in lines]
        vals.append((0, 0, {"product_id": self.service.id, "product_uom_qty": 1}))
        if delivery:
            vals.append((0, 0, {"product_id": self.carrier.product_id.id, "product_uom_qty": 1,
                                "is_delivery": True}))
        return self.env["sale.order"].create({"partner_id": self.partner.id, "order_line": vals})

    def _rows(self, form):
        rows = []
        for index in range(len(form.np_cargo_detail_ids)):
            with patch(CALL, return_value=PRICE), form.np_cargo_detail_ids.edit(index) as row:
                rows.append((row.np_tires_wheels_id, row.np_amount))
        return rows

    # ---- scenario 1: all the goods of one type ----
    def test_one_type_by_the_category(self):
        self.carrier.np_cargo_type = "Pallet"           # the goods win over the delivery method
        form = self._form(self._goods((self.cup, 2), (self.plate, 4)))
        self.assertEqual(form.np_cargo_type, "Parcel")
        self.assertEqual(form.np_cargo_auto_note, "The cargo type is set by the category 'Посуд'.")
        self.assertFalse(form.np_cargo_auto_warning)

    def test_product_type_wins_and_several_sources(self):
        self.plate.np_cargo_type = "Pallet"
        self.cup.np_cargo_type = "Pallet"
        form = self._form(self._goods((self.cup, 1), (self.plate, 1)))
        self.assertEqual(form.np_cargo_type, "Pallet")
        self.assertEqual(form.np_cargo_auto_note, "The cargo type is set by the goods of the order.")

    def test_no_type_anywhere_is_the_delivery_method_without_hint(self):
        self.carrier.np_cargo_type = "Pallet"
        form = self._form(self._goods((self.mat, 1)))
        self.assertEqual(form.np_cargo_type, "Pallet")
        self.assertFalse(form.np_cargo_auto_note)
        self.assertFalse(form.np_cargo_auto_warning)

    def test_only_services_keep_the_delivery_method(self):
        form = self._form(self._goods())
        self.assertEqual(form.np_cargo_type, "Parcel")
        self.assertFalse(form.np_cargo_auto_note)

    # ---- scenario 2: tires and wheels, the table of kinds from the order ----
    def test_tires_kinds_from_the_order(self):
        form = self._form(self._goods((self.tire, 4), (self.rim, 4)))
        self.assertEqual(form.np_cargo_type, "TiresWheels")
        # test mode: the same kinds of the test directory (by Ref); quantity of the lines
        self.assertEqual(self._rows(form), [(self.test_tyre, 4), (self.test_wheel, 4)])
        self.assertAlmostEqual(form.np_total_weight, 9.0 * 4 + 7.0 * 4, places=3)   # weight of the directory
        self.assertEqual(form.np_cargo_auto_note, "The type and the kinds are set by the goods of the order. "
                                                  "The quantity is taken from the order lines.")
        self.assertFalse(form.np_cargo_auto_warning)
        wiz = self._fill(form).save()
        self._confirm(wiz)
        order = wiz.order_id
        self.assertEqual([(r.np_tires_wheels_id, r.np_amount) for r in order.np_cargo_detail_ids],
                         [(self.test_tyre, 4), (self.test_wheel, 4)])

    def test_one_kind_in_two_lines_is_one_row(self):
        form = self._form(self._goods((self.tire, 2), (self.tire, 2)))
        self.assertEqual(self._rows(form), [(self.test_tyre, 4)])

    def test_production_delivery_method_takes_the_kind_itself(self):
        self.carrier.prod_environment = True
        self.assertEqual(self.tyre._np_for_mode(self.carrier), self.tyre)
        self.carrier.prod_environment = False
        self.assertEqual(self.tyre._np_for_mode(self.carrier), self.test_tyre)
        self.assertEqual(self.test_tyre._np_for_mode(self.carrier), self.test_tyre)

    def test_kind_missing_in_the_test_directory(self):
        self.test_wheel.unlink()
        form = self._form(self._goods((self.tire, 4), (self.rim, 2)))
        self.assertEqual(self._rows(form), [(self.test_tyre, 4), (self.env["np.tires.wheels"], 2)])
        self.assertIn("The kind 'Диск легковий R 15-17' of the product is not in the directory of the test mode",
                      form.np_cargo_auto_warning)

    # ---- scenario 3: different types ----
    def test_mixed_types_take_the_delivery_method_with_a_hint(self):
        form = self._form(self._goods((self.tire, 4), (self.mat, 1)))
        self.assertEqual(form.np_cargo_type, "Parcel")
        self.assertEqual(
            form.np_cargo_auto_warning,
            "The order has different cargo types (Tires and wheels, Parcels and cargo). The type of the delivery "
            "method is chosen: check it by hand. For two types make two waybills: after the first waybill is "
            "created, change the type in the waybill of the second transfer (button 'Change waybill').")
        self.assertFalse(form.np_cargo_auto_note)
        form.np_cargo_type = "TiresWheels"             # by hand: allowed, the hint stays
        self.assertTrue(form.np_cargo_auto_warning)

    # ---- scenario 4: tires without a kind ----
    def test_tires_without_kind(self):
        self.tires.np_tires_wheels_id = False
        form = self._form(self._goods((self.tire, 4)))
        self.assertEqual(form.np_cargo_type, "TiresWheels")
        self.assertEqual(self._rows(form), [(self.env["np.tires.wheels"], 4)])   # the quantity of the line
        self.assertEqual(
            form.np_cargo_auto_warning,
            "No kind of tires/wheels is set for 'Шина 205/55 R16', neither on the product nor in its category. "
            "Choose the kind in the table by hand or set it on the product or the category.")
        with form.np_cargo_detail_ids.edit(0) as row:
            row.np_tires_wheels_id = self.test_tyre
        self.assertFalse(form.np_cargo_auto_warning)

    # ---- scenario 5: documents with another type ----
    def test_documents_go_with_the_parcel(self):
        order = self._goods((self.cup, 2), (self.coupon, 1))
        form = self._form(order)
        self.assertEqual(form.np_cargo_type, "Parcel")
        self.assertEqual(form.np_cargo_auto_note, "Documents go with the other goods: no separate type 'Documents' "
                                                  "is needed. The weight of the documents is added to the weight "
                                                  "of the waybill.")
        self.assertAlmostEqual(form.np_goods_weight, 0.3 * 2 + 0.05, places=3)

    def test_documents_with_tires_are_not_added_to_the_weight(self):
        form = self._form(self._goods((self.tire, 4), (self.coupon, 1)))
        self.assertEqual(form.np_cargo_type, "TiresWheels")
        self.assertIn("the weight of the documents is not added to it", form.np_cargo_auto_note)
        self.assertAlmostEqual(form.np_total_weight, 9.0 * 4, places=3)

    # ---- scenario 6: only documents ----
    def test_only_documents_take_the_nearest_weight_step(self):
        for qty, step in ((1, "0.5"), (5, "1")):       # 0.2 kg -> 0.5; 1.0 kg -> 1
            form = self._form(self._goods((self.contract, qty)))
            self.assertEqual(form.np_cargo_type, "Documents")
            self.assertEqual(form.np_documents_weight, step, qty)
        form = self._form(self._goods((self.coupon, 1)))      # 0.05 kg -> 0.1
        self.assertEqual(form.np_documents_weight, "0.1")
        form = self._form(self._goods((self.contract, 1)))
        self.assertEqual(form.np_cargo_auto_note,
                         "The cargo type is set by the category 'Документи'.\nThe weight is the nearest step "
                         "(0.1 / 0.5 / 1 kg) not below the weight of the goods, 0.20 kg.")

    def test_documents_heavier_than_1_kg(self):
        form = self._form(self._goods((self.contract, 8)))     # 1.6 kg
        self.assertEqual(form.np_cargo_type, "Documents")
        self.assertFalse(form.np_documents_weight)
        self.assertIn("The documents weigh 1.60 kg", form.np_cargo_warning)
        self.assertIn("Choose 'Parcels and cargo'", form.np_cargo_warning)
        self.assertNotIn("nearest step", form.np_cargo_auto_note)

    # ---- the type of the window is not written anywhere and not changed on a second opening ----
    def test_type_chosen_by_hand_is_kept_on_reopening(self):
        order = self._goods((self.cup, 2))
        form = self._fill(self._form(order))
        form.np_cargo_type = "Pallet"
        self._confirm(form.save())
        self.assertEqual(order.np_cargo_type, "Pallet")
        self.assertFalse(self.cup.np_cargo_type)        # nothing written to the product or the category
        self.assertEqual(self.dishes.np_cargo_type, "Parcel")
        form = self._form(order)
        self.assertEqual(form.np_cargo_type, "Pallet")
        self.assertFalse(form.np_cargo_auto_warning)    # the goods did not change
        self.assertFalse(form.np_cargo_auto_note)       # the window type is not the type by the goods

    def test_goods_changed_after_the_save(self):
        order = self._goods((self.cup, 2))
        self._confirm(self._fill(self._form(order)).save())
        self.assertEqual(order.np_cargo_type, "Parcel")
        self.assertTrue(order.np_cargo_goods_key)
        order.order_line.filtered(lambda l: l.product_id == self.cup).product_id = self.tire
        form = self._form(order)
        self.assertEqual(form.np_cargo_type, "Parcel")  # not changed
        self.assertEqual(form.np_cargo_auto_warning,
                         "The goods of the order changed after it was saved: by the goods the cargo type is "
                         "'Tires and wheels', in the window 'Parcels and cargo'. The type is not changed: check "
                         "it by hand.")
        order.np_cargo_goods_key = False                # an order saved before 19.0.1.55.0: no hint
        self.assertFalse(self._form(order).np_cargo_auto_warning)

    def test_tires_quantity_changed_after_the_save(self):
        order = self._goods((self.tire, 4))
        self._confirm(self._fill(self._form(order)).save())
        order.order_line.filtered(lambda l: l.product_id == self.tire).product_uom_qty = 2
        form = self._form(order)
        self.assertEqual(self._rows(form), [(self.test_tyre, 4)])   # the saved table
        self.assertIn("the kinds and quantities of the table may not match the order", form.np_cargo_auto_warning)

    # ---- description: documents beside other goods are not named ----
    def test_description_without_documents_beside_other_goods(self):
        order = self._goods((self.cup, 1), (self.coupon, 1), delivery=False)
        order.np_cargo_type = "Parcel"
        self.assertEqual(self.carrier._np_goods_description(order), "Чашка 300 мл")
        only = self._goods((self.contract, 1), (self.coupon, 1), delivery=False)
        only.np_cargo_type = "Parcel"                    # documents only, sent as a parcel by hand
        self.assertEqual(self.carrier._np_goods_description(only), "Договір (оригінал), Гарантійний талон")
