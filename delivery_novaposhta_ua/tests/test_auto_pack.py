"""Automatic packing (one place): the plain rule (np_utils.pack_one_seat), the order method
(sale.order._np_pack_order) and the suggestion of the "Add shipping method" window."""
from contextlib import contextmanager
from unittest.mock import patch

from odoo import Command
from odoo.tests import Form, tagged

from odoo.addons.delivery_novaposhta_ua.models import np_utils

from .common import NpOrderCase

pack = np_utils.pack_one_seat


def item(key, dims, qty=1, separate=False):
    return {"key": key, "dims": dims, "qty": qty, "separate": separate}


def box(key, group, dims, base_weight=0.0, max_weight=0.0):
    return {"key": key, "group": group, "dims": dims, "base_weight": base_weight, "max_weight": max_weight}


COASTER = (10, 12, 6)                       # 720 cm3
OWN_S = box("own_s", "own", (20, 15, 10))   # 3000 cm3
OWN_L = box("own_l", "own", (30, 20, 10))   # 6000 cm3
NP_M = box("np_m", "np", (25, 20, 10))      # 5000 cm3


@tagged("post_install", "-at_install")
class TestNpPackRule(NpOrderCase):
    """The rule itself, plain values."""

    def _key(self, res):
        return res["box"]["key"] if res["box"] else None

    def test_priority_own_np_smallest(self):
        items = [item("a", (10, 10, 10))]
        boxes = [OWN_L, NP_M]
        self.assertEqual(self._key(pack(items, boxes, "own_first")), "own_l")
        self.assertEqual(self._key(pack(items, boxes, "np_first")), "np_m")
        self.assertEqual(self._key(pack(items, boxes, "smallest")), "np_m")
        self.assertEqual(self._key(pack(items, [OWN_S, OWN_L, NP_M], "smallest")), "own_s")

    def test_smallest_of_the_group(self):
        res = pack([item("a", (10, 10, 10))], [OWN_L, OWN_S, NP_M], "own_first")
        self.assertEqual(self._key(res), "own_s")
        self.assertAlmostEqual(res["fill"], 1000 / 3000)

    def test_other_group_when_nothing_fits_in_the_preferred_one(self):
        items = [item("a", COASTER, 4)]           # 2880 cm3: needs 3600 cm3
        self.assertEqual(self._key(pack(items, [OWN_S, NP_M], "own_first")), "np_m")
        self.assertEqual(self._key(pack(items, [OWN_S, OWN_L], "np_first")), "own_l")

    def test_equal_volume_lighter_box_wins(self):
        heavy = box("heavy", "own", (20, 15, 10), base_weight=0.5)
        light = box("light", "own", (15, 20, 10), base_weight=0.2)
        self.assertEqual(self._key(pack([item("a", (5, 5, 5))], [heavy, light], "own_first")), "light")

    # ---- the box of the product: lower bound ----

    def test_everything_fits_the_box_of_the_product(self):
        big = box("big", "own", (30, 30, 30))
        res = pack([item("a", COASTER)], [OWN_S, NP_M, big], "np_first", product_box_keys=["big"])
        self.assertEqual(self._key(res), "big")
        self.assertTrue(res["from_product_box"])

    def test_box_of_the_product_is_the_lower_bound(self):
        xs = box("xs", "own", (12, 15, 8))          # 1440 cm3: too small for 3 coasters
        res = pack([item("a", COASTER, 3)], [xs, OWN_S, OWN_L], "own_first", product_box_keys=["xs"])
        self.assertEqual(self._key(res), "own_s")
        self.assertTrue(res["product_box_too_small"])
        self.assertFalse(res["from_product_box"])
        # a long thin box would hold a long item, but it is smaller than the box of the product
        stick = [item("s", (25, 5, 5))]
        product_box = box("pb", "own", (20, 20, 20))
        long_box = box("long", "own", (30, 6, 6))
        wide = box("wide", "own", (30, 20, 20))
        self.assertEqual(self._key(pack(stick, [long_box, wide], "own_first")), "long")
        self.assertEqual(self._key(pack(stick, [long_box, wide, product_box], "own_first",
                                        product_box_keys=["pb"])), "wide")

    def test_box_of_the_product_that_cannot_be_used_is_ignored(self):
        # not among the boxes (other data mode): no lower bound
        res = pack([item("a", (5, 5, 5))], [OWN_S], "own_first", product_box_keys=["np_prod"])
        self.assertEqual(self._key(res), "own_s")
        self.assertIsNone(res["product_box"])

    # ---- auto-selection mark ----

    def test_unmarked_box_is_not_chosen(self):
        bag = dict(NP_M, auto=False)
        items = [item("a", COASTER, 4)]
        self.assertEqual(pack(items, [OWN_S, bag], "own_first")["status"], "no_fit")
        self.assertEqual(self._key(pack(items, [OWN_S, dict(NP_M, auto=True)], "own_first")), "np_m")
        self.assertEqual(pack(items, [bag], "own_first")["status"], "no_boxes")

    def test_box_of_the_product_takes_part_without_the_mark(self):
        bag = dict(NP_M, auto=False)
        res = pack([item("a", COASTER, 4)], [OWN_S, bag], "own_first", product_box_keys=["np_m"])
        self.assertEqual(self._key(res), "np_m")
        self.assertTrue(res["from_product_box"])
        # as the lower bound too: the own box is bigger than the unmarked box of the product
        small_bag = dict(box("bag", "np", (12, 15, 8)), auto=False)
        res = pack([item("a", COASTER, 3)], [small_bag, OWN_S], "np_first", product_box_keys=["bag"])
        self.assertEqual(self._key(res), "own_s")
        self.assertTrue(res["product_box_too_small"])

    def test_dimensions_in_the_name(self):
        self.assertTrue(np_utils.name_has_dims("Пакет для одягу 2кг 39×29×7 см"))
        self.assertTrue(np_utils.name_has_dims("Box 40x30x20"))
        self.assertTrue(np_utils.name_has_dims("Коробка 12,5 х 15 х 8"))
        self.assertFalse(np_utils.name_has_dims("Коробка XS"))
        self.assertFalse(np_utils.name_has_dims("Коробка 2кг"))

    # ---- statuses ----

    def test_no_lines(self):
        self.assertEqual(pack([], [OWN_S], "own_first")["status"], "no_lines")

    def test_no_dimensions(self):
        res = pack([item("a", COASTER), item("b", None), item("c", None)], [OWN_S], "own_first")
        self.assertEqual(res["status"], "no_dims")
        self.assertEqual(res["problem_keys"], ["b", "c"])
        self.assertIsNone(res["box"])

    def test_one_place_ignores_pack_separately(self):
        # "Pack separately" is the business of pack_seats (test_multi_seat.py): one place packs what it gets
        res = pack([item("a", (5, 5, 5), separate=True), item("b", (5, 5, 5))], [OWN_S], "own_first")
        self.assertEqual(res["status"], "ok")

    def test_no_box_fits(self):
        big = box("l", "own", (40, 30, 20))         # 24000 cm3
        res = pack([item("a", (30, 30, 48))], [OWN_S, big], "own_first")   # 43200 cm3
        self.assertEqual(res["status"], "no_fit")
        self.assertEqual(res["largest"]["key"], "l")
        self.assertAlmostEqual(res["goods_volume"], 43200)
        self.assertAlmostEqual(res["needed_volume"], 54000)

    def test_no_boxes(self):
        self.assertEqual(pack([item("a", COASTER)], [], "own_first")["status"], "no_boxes")
        no_dims = box("x", "own", (0, 10, 10))
        self.assertEqual(pack([item("a", COASTER)], [no_dims], "own_first")["status"], "no_boxes")

    def test_max_weight_of_the_box(self):
        weak = box("weak", "own", (20, 15, 10), base_weight=0.3, max_weight=2.0)
        res = pack([item("a", (5, 5, 5))], [weak, OWN_L], "own_first", goods_weight=1.8)   # 2.1 > 2
        self.assertEqual(self._key(res), "own_l")
        res = pack([item("a", (5, 5, 5))], [weak, OWN_L], "own_first", goods_weight=1.5)
        self.assertEqual(self._key(res), "weak")

    def test_parcel_locker_takes_only_boxes_up_to_60_40_30(self):
        huge = box("huge", "own", (70, 40, 30))
        locker = box("locker", "own", (60, 40, 30))
        items = [item("a", (50, 35, 25))]
        self.assertEqual(self._key(pack(items, [huge], "own_first")), "huge")
        self.assertEqual(pack(items, [huge], "own_first", postomat=True)["status"], "no_fit")
        self.assertEqual(self._key(pack(items, [huge, locker], "own_first", postomat=True)), "locker")

    # ---- 80 % and rows ----

    def test_coasters_three_fit_four_do_not(self):
        self.assertEqual(np_utils.grid_count(COASTER, (20, 15, 10)), 3)
        self.assertEqual(self._key(pack([item("a", COASTER, 3)], [OWN_S], "own_first")), "own_s")
        self.assertEqual(pack([item("a", COASTER, 4)], [OWN_S], "own_first")["status"], "no_fit")
        # four do not fit by 80 % (2880 > 2400 cm3) and not in rows (3 < 4) either
        self.assertGreater(4 * 720, 0.8 * 3000)

    def test_three_cubes_18_do_not_fit_a_30_cube(self):
        cube = box("c30", "own", (30, 30, 30))
        res = pack([item("a", (18, 18, 18), 3)], [cube], "own_first")    # 65 % by volume
        self.assertEqual(res["status"], "no_fit")
        self.assertEqual(np_utils.grid_count((18, 18, 18), (30, 30, 30)), 1)

    def test_an_item_may_be_turned(self):
        self.assertEqual(self._key(pack([item("a", (10, 30, 20))], [box("b", "own", (30, 20, 13))],
                                        "own_first")), "b")


@tagged("post_install", "-at_install")
class TestNpPackOrder(NpOrderCase):
    """sale.order._np_pack_order on records and the window."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        Package = cls.env["stock.package.type"]
        cls.own_s = Package.create({"name": "Коробка S", "packaging_length": 200, "width": 150, "height": 100,
                                    "base_weight": 0.1})
        cls.own_l = Package.create({"name": "Коробка L", "packaging_length": 400, "width": 300, "height": 200,
                                    "base_weight": 0.4})
        cls.np_m = Package.create({"name": "НП M", "package_carrier_type": "novaposhta", "np_pack_ref": "ap-m",
                                   "packaging_length": 250, "width": 200, "height": 100})
        cls.np_prod = Package.create({"name": "НП бой", "package_carrier_type": "novaposhta",
                                      "np_pack_ref": "ap-p", "np_prod_environment": True,
                                      "packaging_length": 100, "width": 100, "height": 100})
        cls.np_no_ref = Package.create({"name": "НП без Ref", "package_carrier_type": "novaposhta",
                                        "packaging_length": 100, "width": 100, "height": 100})
        cls.boxes = cls.own_s | cls.own_l | cls.np_m | cls.np_prod | cls.np_no_ref
        Product = cls.env["product.product"]
        cls.coaster = Product.create({"name": "Підстаканник", "type": "consu", "weight": 0.1,
                                      "np_item_length_cm": 10, "np_item_width_cm": 12, "np_item_height_cm": 6})
        cls.vase = Product.create({"name": "Ваза", "type": "consu", "weight": 1.0, "np_pack_separately": True,
                                   "np_item_length_cm": 10, "np_item_width_cm": 10, "np_item_height_cm": 10})
        cls.plain = Product.create({"name": "Без розмірів", "type": "consu"})

    @contextmanager
    def _only_boxes(self, boxes=None):
        """Only the boxes of this test are seen (boxes of the database are left out); the filter of
        _np_pack_boxes itself still works."""
        SaleOrder = type(self.env["sale.order"])
        real = SaleOrder._np_pack_boxes
        allowed = self.boxes if boxes is None else boxes
        with patch.object(SaleOrder, "_np_pack_boxes", lambda order, carrier: real(order, carrier) & allowed):
            yield

    def _order_of(self, *lines):
        return self.env["sale.order"].create({
            "partner_id": self.partner.id,
            "order_line": [(0, 0, {"product_id": p.id, "product_uom_qty": q}) for p, q in lines]})

    def _form(self, order, lang=None):
        env = self.env(context=dict(self.env.context, lang=lang)) if lang else self.env
        return Form(env["choose.delivery.carrier"].with_context(
            default_order_id=order.id, default_carrier_id=self.carrier.id))

    # ---- boxes ----

    def test_boxes_by_data_mode_and_own_boxes(self):
        order = self._order_of((self.coaster, 1))
        boxes = order._np_pack_boxes(self.carrier)
        self.assertIn(self.own_s, boxes)            # own box: no delivery method
        self.assertIn(self.np_m, boxes)
        self.assertNotIn(self.np_prod, boxes)       # production box for a test carrier
        self.assertNotIn(self.np_no_ref, boxes)     # not loaded from Nova Poshta
        self.carrier.prod_environment = True
        boxes = order._np_pack_boxes(self.carrier)
        self.assertIn(self.np_prod, boxes)
        self.assertNotIn(self.np_m, boxes)
        self.assertIn(self.own_s, boxes)

    def test_result_of_the_order(self):
        order = self._order_of((self.coaster, 3))
        with self._only_boxes():
            res = order._np_pack_order(self.carrier)
        self.assertEqual(res["status"], "ok")
        self.assertEqual(len(res["seats"]), 1)
        seat = res["seats"][0]
        self.assertEqual(seat["package"], self.own_s)
        self.assertEqual(seat["group"], "own")
        self.assertEqual(seat["dims_cm"], (20, 15, 10))
        self.assertAlmostEqual(seat["goods_volume_cm3"], 2160)
        self.assertAlmostEqual(seat["fill"], 0.72)
        self.assertAlmostEqual(seat["goods_weight"], 0.3)
        self.assertAlmostEqual(seat["weight"], 0.4)
        self.assertEqual(seat["contents"], {self.coaster: 3})

    def test_unit_of_quantity_and_combo(self):
        dozen = self.env.ref("uom.product_uom_dozen")
        order = self.env["sale.order"].create({
            "partner_id": self.partner.id,
            "order_line": [(0, 0, {"product_id": self.coaster.id, "product_uom_qty": 1,
                                   "product_uom_id": dozen.id})]})     # 12 coasters
        self.assertEqual(order._np_pack_order(self.carrier)["goods_volume_cm3"], 12 * 720)
        # combo: the item lines are packed, the combo line itself is not (it has no dimensions here)
        combo = self.env["product.combo"].create(
            {"name": "Набір", "combo_item_ids": [Command.create({"product_id": self.coaster.id})]})
        menu = self.env["product.product"].create({"name": "Комбо", "type": "combo",
                                                   "combo_ids": [Command.set(combo.ids)]})
        order = self._order_of()
        combo_line = self.env["sale.order.line"].create({"order_id": order.id, "product_id": menu.id})
        self.env["sale.order.line"].create({
            "order_id": order.id, "product_id": self.coaster.id, "product_uom_qty": 2,
            "combo_item_id": combo.combo_item_ids.id, "linked_line_id": combo_line.id})
        self.assertEqual(order._np_pack_lines().product_id, self.coaster)
        with self._only_boxes():
            res = order._np_pack_order(self.carrier)
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["goods_volume_cm3"], 2 * 720)

    def test_messages_in_ukrainian(self):
        self.env["res.lang"]._activate_lang("uk_UA")
        uk = self.env["sale.order"].with_context(lang="uk_UA")

        def message(order, boxes=None):
            with self._only_boxes(boxes):
                order = uk.browse(order.id)
                text = order._np_pack_message(order._np_pack_order(self.carrier))
                return text.replace("\xa0", " ")   # formatLang groups thousands with a no-break space

        text = message(self._order_of((self.coaster, 3)))
        self.assertEqual(text, "Коробку підібрано автоматично. Найменша своя коробка, у яку вміщаються "
                               "всі товари: Коробка S 20×15×10 см. Заповнення за об'ємом 72% "
                               "(2 160 з 3 000 см³, ліміт 80%).")
        self.carrier.np_box_priority = "np_first"
        self.assertIn("Найменша коробка НП", message(self._order_of((self.coaster, 3))))
        self.carrier.np_box_priority = "own_first"
        # the box of the product is too small
        xs = self.env["stock.package.type"].create(
            {"name": "Коробка XS", "packaging_length": 120, "width": 150, "height": 80})
        self.coaster.np_default_package_id = xs
        text = message(self._order_of((self.coaster, 3)), self.boxes | xs)
        self.assertIn("Коробка товару Коробка XS 12×15×8 см замала для 3 шт.", text)
        xs.name = "Коробка XS 12×15×8"       # the size is in the name: not repeated
        text = message(self._order_of((self.coaster, 3)), self.boxes | xs)
        self.assertIn("Коробка товару Коробка XS 12×15×8 замала для 3 шт.", text)
        self.assertNotIn("12×15×8 см", text)
        self.coaster.np_default_package_id = False
        text = message(self._order_of((self.coaster, 1), (self.plain, 1), (self.vase, 1)))
        self.assertEqual(text, "Не вдалося запропонувати коробку. Заповніть розміри (довжина, ширина, "
                               "висота) у товарі: «Без розмірів». Без них упаковку розрахувати не можна.")
        # the vase packed separately with other goods: two places (texts in test_multi_seat.py)
        text = message(self._order_of((self.coaster, 1), (self.vase, 1)))
        self.assertTrue(text.startswith("Замовлення автоматично розбито на місця: 2."))
        big = self.env["product.product"].create({
            "name": "Велике", "type": "consu", "np_item_length_cm": 30, "np_item_width_cm": 30,
            "np_item_height_cm": 48})
        text = message(self._order_of((big, 1)))
        self.assertEqual(text, "Жодна коробка не підходить. Перевірено свої коробки та коробки НП. Товари "
                               "займають 43 200 см³, з запасом 80% потрібна коробка від 54 000 см³, а "
                               "найбільша доступна: Коробка L 40×30×20 см, 24 000 см³.")
        text = message(self._order_of((self.coaster, 1)), self.env["stock.package.type"])
        self.assertEqual(text, "Немає жодної підходящої коробки: додайте свої коробки в Складі або "
                               "позначте коробки (в тому числі НП) для автопідбору в Типи упаковки.")
        self.own_s.np_autopack = self.own_l.np_autopack = self.np_m.np_autopack = False
        self.assertIn("Немає жодної підходящої коробки", message(self._order_of((self.coaster, 1))))

    # ---- the window ----

    def test_window_opens_with_the_suggestion_and_keeps_manual_changes(self):
        order = self._order_of((self.coaster, 3))
        with self._only_boxes():
            form = self._form(order)
            self.assertEqual(form.np_pack_status, "ok")
            self.assertEqual(form.np_package_type_id, self.own_s)
            self.assertEqual(form.np_packaging_kind, "own")
            self.assertEqual((form.np_length_cm, form.np_width_cm, form.np_height_cm), (20, 15, 10))
            self.assertTrue(form.np_pack_show)
            self.assertFalse(form.np_fit_warning)
            form.np_package_type_id = self.own_l
            self.assertEqual(form.np_package_type_id, self.own_l)
            self.assertFalse(form.np_pack_show)          # the message is about another box
            form.np_height_cm = 25
            # other edits do not bring the suggestion back
            form.np_city_id = self.city
            form.np_warehouse_id = self.branch
            form.np_recipient_last_name = "Шевченко"
            form.np_recipient_first_name = "Тарас"
            form.np_recipient_phone = "0671234567"
            self.assertEqual(form.np_package_type_id, self.own_l)
            self.assertEqual(form.np_height_cm, 25)
            wiz = form.save()
        self.assertEqual(wiz.np_package_type_id, self.own_l)
        self.assertEqual(wiz.np_height_cm, 25)

    def test_window_switches_the_packaging_to_the_box_of_the_other_group(self):
        order = self._order_of((self.coaster, 4))      # own S is too small, NP M fits
        with self._only_boxes(self.own_s | self.np_m):
            form = self._form(order)
        self.assertEqual(form.np_package_type_id, self.np_m)
        self.assertEqual(form.np_packaging_kind, "np")
        self.assertTrue(form.np_pack_show)

    def test_unmarked_nova_poshta_box_is_not_chosen_and_marked_one_is(self):
        order = self._order_of((self.coaster, 4))      # own S is too small, NP M fits
        self.np_m.np_autopack = False
        with self._only_boxes(self.own_s | self.np_m):
            # the unmarked NP box is not taken: the goods are split into two own S boxes instead
            res = order._np_pack_order(self.carrier)
            self.assertEqual(res["status"], "ok_multi")
            self.assertEqual([seat["package"] for seat in res["seats"]], [self.own_s, self.own_s])
            self.coaster.np_default_package_id = self.np_m          # the owner's choice for the product
            self.assertEqual(order._np_pack_order(self.carrier)["seats"][0]["package"], self.np_m)
            self.coaster.np_default_package_id = False
            self.np_m.np_autopack = True
            self.assertEqual(order._np_pack_order(self.carrier)["seats"][0]["package"], self.np_m)

    def test_fit_hint_with_rows_and_the_packing_message(self):
        """The packing message is shown, the fit hint is not; a box changed by hand that holds too few
        coasters in rows brings the fit hint (the packing message is hidden)."""
        order = self._order_of((self.coaster, 4))
        std = self.env["stock.package.type"].create({
            "name": "Коробка (1 кг) стандартна", "packaging_length": 240, "width": 170, "height": 98})
        with self._only_boxes(self.own_s | self.np_m):
            form = self._form(order)
            self.assertTrue(form.np_pack_show)
            self.assertFalse(form.np_fit_warning)
            form.np_packaging_kind = "own"
            form.np_package_type_id = std
            self.assertFalse(form.np_pack_show)
            self.assertIn("holds 2 pcs, the order has 4 pcs", form.np_fit_warning)

    # ---- parcel locker: the suggestion follows the destination ----

    def _locker_setup(self):
        Package = self.env["stock.package.type"]
        big = Package.create({"name": "Коробка (30 кг) з наповнювачем", "packaging_length": 700, "width": 400,
                              "height": 420})                                # bigger than a parcel locker
        mid = Package.create({"name": "НП 60x40x30", "package_carrier_type": "novaposhta",
                              "np_pack_ref": "ap-60", "packaging_length": 600, "width": 400, "height": 300})
        locker = self.env["np.warehouse"].create({
            "ref": "pm-1", "name": "Поштомат №7", "city_id": self.city.id, "kind": "postomat"})
        return big, mid, locker

    def test_parcel_locker_replaces_the_suggestion_and_back(self):
        big, _mid, _locker = self._locker_setup()
        order = self._order_of((self.coaster, 100))                    # 72 000 cm3
        with self._only_boxes(big):
            form = self._form(order)
            self.assertEqual(form.np_delivery_kind, "warehouse")
            self.assertEqual(form.np_package_type_id, big)
            self.assertTrue(form.np_pack_show)
            form.np_delivery_kind = "postomat"
            self.assertEqual(form.np_pack_status, "no_fit")
            self.assertFalse(form.np_package_type_id)
            self.assertEqual((form.np_length_cm, form.np_width_cm, form.np_height_cm), (0, 0, 0))
            self.assertIn("No box fits", form.np_pack_message)
            self.assertTrue(form.np_pack_show)
            self.assertNotIn("bigger than a parcel locker", form.np_cargo_warning or "")
            form.np_delivery_kind = "warehouse"
            self.assertEqual(form.np_pack_status, "ok")
            self.assertEqual(form.np_package_type_id, big)
            self.assertTrue(form.np_pack_show)

    def test_parcel_locker_takes_a_box_within_the_limit(self):
        big, mid, _locker = self._locker_setup()
        order = self._order_of((self.coaster, 20))                     # 14 400 cm3
        with self._only_boxes(big | mid):
            form = self._form(order)                                   # own first: the big own box
            self.assertEqual(form.np_package_type_id, big)
            form.np_delivery_kind = "postomat"
            self.assertEqual(form.np_package_type_id, mid)
            self.assertEqual(form.np_packaging_kind, "np")
            self.assertEqual((form.np_length_cm, form.np_width_cm, form.np_height_cm), (60, 40, 30))
            self.assertTrue(form.np_pack_show)

    def test_box_chosen_by_hand_is_kept_when_the_destination_changes(self):
        big, _mid, _locker = self._locker_setup()
        order = self._order_of((self.coaster, 100))
        with self._only_boxes(big):
            form = self._form(order)
            form.np_package_type_id = self.own_l
            form.np_delivery_kind = "postomat"
            self.assertEqual(form.np_package_type_id, self.own_l)
            self.assertEqual(form.np_pack_status, "ok")                # the old suggestion is not redone
            self.assertFalse(form.np_pack_show)

    def _addresses(self, locker, locker_first):
        Address = self.env["np.partner.address"]
        branch_row = Address.create({"partner_id": self.partner.id, "kind": "warehouse", "city_id": self.city.id,
                                     "warehouse_id": self.branch.id, "sequence": 2 if locker_first else 1})
        locker_row = Address.create({"partner_id": self.partner.id, "kind": "postomat", "city_id": self.city.id,
                                     "warehouse_id": locker.id, "sequence": 1 if locker_first else 2})
        return branch_row, locker_row

    def test_saved_parcel_locker_address_redoes_the_suggestion(self):
        big, _mid, locker = self._locker_setup()
        self.branch.max_weight_place = 0      # 10 kg of goods: the limit of one place is not this test
        branch_row, locker_row = self._addresses(locker, locker_first=False)
        order = self._order_of((self.coaster, 100))
        with self._only_boxes(big):
            form = self._form(order)
            self.assertEqual(form.np_saved_address_id, branch_row)
            self.assertEqual(form.np_package_type_id, big)
            form.np_saved_address_id = locker_row
            self.assertEqual(form.np_warehouse_id, locker)
            self.assertEqual(form.np_pack_status, "no_fit")
            self.assertFalse(form.np_package_type_id)
            form.np_saved_address_id = branch_row
            self.assertEqual(form.np_package_type_id, big)

    def test_window_opened_with_a_parcel_locker(self):
        big, _mid, locker = self._locker_setup()
        self._addresses(locker, locker_first=True)
        order = self._order_of((self.coaster, 100))
        with self._only_boxes(big):
            form = self._form(order)
        self.assertEqual(form.np_delivery_kind, "postomat")
        self.assertEqual(form.np_pack_status, "no_fit")
        self.assertFalse(form.np_package_type_id)

    def test_no_green_message_with_a_box_bigger_than_a_parcel_locker(self):
        big, _mid, locker = self._locker_setup()
        order = self._order_of((self.coaster, 100))
        wiz = self.env["choose.delivery.carrier"].with_context(
            default_order_id=order.id, default_carrier_id=self.carrier.id).create({
                "np_delivery_kind": "postomat", "np_city_id": self.city.id, "np_warehouse_id": locker.id,
                "np_packaging_kind": "own", "np_package_type_id": big.id, "np_pack_status": "ok",
                "np_pack_package_id": big.id, "np_pack_message": "Box chosen automatically."})
        self.assertTrue(wiz._np_pack_untouched())
        self.assertFalse(wiz.np_pack_show)
        self.assertIn("bigger than a parcel locker", wiz.np_cargo_warning)

    def test_window_without_a_box_for_other_statuses(self):
        order = self._order_of((self.coaster, 1), (self.plain, 1))
        with self._only_boxes():
            form = self._form(order)
            self.assertEqual(form.np_pack_status, "no_dims")
            self.assertFalse(form.np_package_type_id)
            self.assertIn("Без розмірів", form.np_pack_message)
            self.assertTrue(form.np_pack_show)
            form.np_length_cm = 30                       # the manager types the dimensions
            self.assertFalse(form.np_pack_show)

    def test_window_does_not_pack_an_order_with_nova_poshta_data(self):
        order = self._order_of((self.coaster, 3))
        order.write({"carrier_id": self.carrier.id, "np_city_id": self.city.id,
                     "np_packaging_kind": "own", "np_package_type_id": self.own_l.id})
        with self._only_boxes():
            form = self._form(order)
        self.assertEqual(form.np_package_type_id, self.own_l)
        self.assertFalse(form.np_pack_status)
        self.assertFalse(form.np_pack_show)

    # ---- forms ----

    def test_forms(self):
        arch = self.env["delivery.carrier"].get_views([(False, "form")])["views"]["form"]["arch"]
        self.assertNotIn("np_default_package_id", arch)
        self.assertIn('name="np_box_priority"', arch)
        self.assertEqual(self.carrier.np_box_priority, "own_first")
        arch = self.env["product.template"].get_views([(False, "form")])["views"]["form"]["arch"]
        self.assertIn('name="np_pack_separately"', arch)
        self.assertIn('name="np_default_package_id"', arch)
