"""Description of the waybill: the product field "NP description", the text built from the goods of the
places, a description typed by hand, 'Update automatically', the limit, the update of a live waybill.
The API is mocked."""
import json
from unittest.mock import patch

from odoo.tests import Form, tagged

from ..models import np_constants as const
from ..models import np_utils
from .test_multi_seat import NpMultiSeatCase
from .test_rate import _price
from .test_ttn import CALL, _fake_np
from .test_update import NpWindowCase, _FakeNp

describe = np_utils.goods_description


@tagged("post_install", "-at_install")
class TestNpDescriptionRule(NpMultiSeatCase):
    """The plain rule (np_utils.goods_description)."""

    def test_no_repeats_no_empty_names_order_kept(self):
        self.assertEqual(describe(["Ваза", " ваза ", "", None, "Глечик", "Ваза"]), "Ваза, Глечик")
        self.assertEqual(describe([]), "")

    def test_whole_names_only(self):
        names = ["a" * 60, "b" * 30, "c" * 20, "d"]
        # 60 + 2 + 30 = 92 fits; "c" * 20 does not: it and every name after it are left out
        self.assertEqual(describe(names), "a" * 60 + ", " + "b" * 30)
        self.assertEqual(describe(["x" * 98, "y"], limit=100), "x" * 98)

    def test_one_long_name_is_cut_at_the_last_space(self):
        name = "Набір " + "дуже " * 30 + "великий"
        text = describe([name, "Ваза"])
        self.assertLessEqual(len(text), const.DESCRIPTION_MAX_LEN)
        self.assertTrue(name.startswith(text))
        self.assertTrue(text.endswith("дуже"))
        self.assertEqual(describe(["x" * 150]), "x" * 100)          # no space: a hard cut
        self.assertEqual(describe(["ab " + "x" * 120], limit=10), "ab")


@tagged("post_install", "-at_install")
class TestNpDescriptionWindow(NpMultiSeatCase):
    """The description in the "Add shipping method" window and in the order."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.jug = cls.env["product.product"].create({
            "name": "Глечик", "type": "consu", "weight": 1.0, "np_pack_separately": True,
            "np_item_length_cm": 10, "np_item_width_cm": 10, "np_item_height_cm": 10})
        cls.service = cls.env["product.product"].create({"name": "Гравіювання", "type": "service"})

    def _three_places(self):
        """Form of an order of 3 coasters, a vase and a jug (both packed separately): three places."""
        order = self._order_of((self.coaster, 3), (self.vase, 1), (self.jug, 1), (self.service, 1))
        with self._only_boxes():
            form = self._form(order)
        self._fill(form)
        self.assertEqual(len(form.np_seat_ids), 3)
        return order, form

    @staticmethod
    def _names_of(wiz):
        names = []
        for row in wiz.np_seat_ids.sorted("sequence"):
            names += [product.product_tmpl_id._np_description_name() for product in row._np_contents()]
        return describe(names)

    def _row_index(self, form, product):
        for index in range(len(form.np_seat_ids)):
            with form.np_seat_ids.edit(index) as row:
                if str(product.id) in (row.np_contents or {}):
                    return index
        raise AssertionError("no place with %s" % product.name)

    def test_new_order_built_from_the_places_after_they_are_computed(self):
        Carrier = type(self.carrier)
        real = Carrier._np_goods_description
        seen = []

        def spy(carrier, order, source=None):
            if source is not None:
                seen.append(source._np_description_contents())
            return real(carrier, order, source=source)

        with patch.object(Carrier, "_np_goods_description", spy):
            order, form = self._three_places()
        # the compute of the description already saw the three places of the automatic packing
        self.assertTrue(seen)
        self.assertEqual(len(seen[0]), 3)
        wiz = form.save()
        self.assertEqual(wiz.np_doc_description, self._names_of(wiz))
        self.assertNotIn("Гравіювання", wiz.np_doc_description)        # services are not goods
        self.assertEqual(sorted(wiz.np_doc_description.split(", ")), ["Ваза", "Глечик", "Підстаканник"])
        self.assertFalse(wiz.np_doc_description_manual)
        self.assertEqual(wiz.np_doc_description_auto, wiz.np_doc_description)

    def test_np_description_of_the_product_instead_of_its_name(self):
        self.coaster.product_tmpl_id.np_description = "Підставка під чашку"
        order = self._order_of((self.coaster, 1), (self.service, 1))
        with self._only_boxes():
            form = self._form(order)
        self.assertEqual(form.np_doc_description, "Підставка під чашку")
        self.assertEqual(self.carrier._np_goods_description(order), "Підставка під чашку")

    def test_removed_place_takes_its_goods_out_of_the_description(self):
        _order, form = self._three_places()
        form.np_seat_ids.remove(index=self._row_index(form, self.vase))
        self.assertNotIn("Ваза", form.np_doc_description)
        wiz = form.save()
        self.assertEqual(wiz.np_doc_description, self._names_of(wiz))
        self.assertEqual(sorted(wiz.np_doc_description.split(", ")), ["Глечик", "Підстаканник"])

    def test_one_place_left_holds_all_the_goods(self):
        _order, form = self._three_places()
        form.np_seat_ids.remove(index=self._row_index(form, self.vase))
        form.np_seat_ids.remove(index=self._row_index(form, self.jug))
        self.assertEqual(sorted(form.np_doc_description.split(", ")), ["Ваза", "Глечик", "Підстаканник"])

    def test_place_added_by_hand_gives_all_the_goods(self):
        _order, form = self._three_places()
        form.np_seat_ids.remove(index=self._row_index(form, self.vase))
        self.assertNotIn("Ваза", form.np_doc_description)
        with form.np_seat_ids.new() as row:
            row.np_length_cm, row.np_width_cm, row.np_height_cm = 10, 10, 10
            row.np_weight = 0.5
        self.assertIn("Ваза", form.np_doc_description)

    def test_typed_description_is_kept_then_update_automatically(self):
        order, form = self._three_places()
        form.np_doc_description = "Посуд"
        self.assertTrue(form.np_doc_description_manual)
        form.np_seat_ids.remove(index=self._row_index(form, self.vase))
        self.assertEqual(form.np_doc_description, "Посуд")
        wiz = form.save()
        with self._only_boxes():
            wiz.action_np_repack()
        self.assertEqual(wiz.np_doc_description, "Посуд")              # 'Recalculate automatically'
        self.assertTrue(wiz.np_doc_description_manual)
        wiz.button_confirm()
        self.assertEqual((order.np_doc_description, order.np_doc_description_manual), ("Посуд", True))
        # opened again: still by hand; 'Update automatically' builds it from the places
        with self._only_boxes(), patch(CALL, return_value=_price()):   # a saved order asks a rate
            again = self._form(order).save()
        self.assertEqual((again.np_doc_description, again.np_doc_description_manual), ("Посуд", True))
        action = again.action_np_refresh_description()
        self.assertEqual(action["res_id"], again.id)
        self.assertFalse(again.np_doc_description_manual)
        self.assertEqual(again.np_doc_description, self._names_of(again))
        again.button_confirm()
        self.assertFalse(order.np_doc_description_manual)

    def test_text_equal_to_the_automatic_one_is_not_by_hand(self):
        _order, form = self._three_places()
        auto = form.np_doc_description
        form.np_doc_description = "Посуд"
        form.np_doc_description = auto + "  "
        self.assertFalse(form.np_doc_description_manual)

    def test_emptied_description_is_built_again(self):
        _order, form = self._three_places()
        auto = form.np_doc_description
        form.np_doc_description = "Посуд"
        self.assertTrue(form.np_doc_description_manual)
        form.np_doc_description = False
        self.assertFalse(form.np_doc_description_manual)
        self.assertEqual(form.np_doc_description, auto)
        # and the places change it again
        form.np_seat_ids.remove(index=self._row_index(form, self.vase))
        self.assertNotIn("Ваза", form.np_doc_description)

    def test_documents_pallets_tires_take_the_name_of_the_type(self):
        """Always in Ukrainian, as in the account of Nova Poshta; 'Parcels and cargo' gives the goods again."""
        _order, form = self._three_places()
        form.np_seat_ids.remove(index=self._row_index(form, self.vase))
        for cargo, text in (("Documents", "Документи"), ("Pallet", "Палети"), ("TiresWheels", "Шини та диски")):
            form.np_cargo_type = cargo
            self.assertEqual(form.np_doc_description, text, cargo)
            self.assertFalse(form.np_doc_description_manual, cargo)
        form.np_cargo_type = "Parcel"
        self.assertEqual(sorted(form.np_doc_description.split(", ")), ["Ваза", "Глечик", "Підстаканник"])

    def test_typed_description_stays_on_another_type(self):
        _order, form = self._three_places()
        form.np_doc_description = "Кераміка"
        form.np_cargo_type = "Pallet"
        self.assertEqual(form.np_doc_description, "Кераміка")
        self.assertTrue(form.np_doc_description_manual)

    def test_order_without_description_sends_the_name_of_the_type(self):
        order = self._order_of((self.coaster, 3))
        order.np_cargo_type = "Documents"
        self.assertEqual(self.carrier._np_goods_description(order), "Документи")

    def test_saved_places_of_the_order_give_the_description_of_the_waybill(self):
        order = self._order_of((self.coaster, 3), (self.vase, 1), (self.jug, 1))
        order.write(order._np_seat_write_vals([
            self._seat(self.own_s, contents={self.coaster: 3}), self._seat(self.own_s, contents={self.jug: 1})]))
        self.assertEqual(self.carrier._np_goods_description(order), "Підстаканник, Глечик")
        order.write(order._np_seat_write_vals([
            self._seat(self.own_s, contents={self.coaster: 3}), self._seat(self.own_s, manual=True)]))
        self.assertEqual(self.carrier._np_goods_description(order), "Підстаканник, Ваза, Глечик")
        order.write(order._np_seat_write_vals([]))
        self.assertEqual(self.carrier._np_goods_description(order), "Підстаканник, Ваза, Глечик")

    def test_button_and_field_in_the_views(self):
        arch = self.env["choose.delivery.carrier"].get_views([(False, "form")])["views"]["form"]["arch"]
        self.assertRegex(arch, r'name="action_np_refresh_description"[^>]*invisible="np_view_only or \(np_seats_locked or ')
        product_arch = self.env["product.template"].get_views([(False, "form")])["views"]["form"]["arch"]
        self.assertIn('name="np_description"', product_arch)
        self.assertFalse(self.env["product.template"]._fields["np_description"].translate)


@tagged("post_install", "-at_install")
class TestNpDescriptionUpdate(NpWindowCase, NpMultiSeatCase):
    """A live waybill of three places: removing a place changes the description sent by 'Update'."""

    def setUp(self):
        super().setUp()
        self.jug = self.env["product.product"].create({"name": "Глечик", "type": "consu", "weight": 1.0})
        order = self._waybill_order()
        order.write(order._np_seat_write_vals([
            self._seat(self.own_s, (20, 15, 10), 0.4, contents={self.coaster: 3}),
            self._seat(self.own_s, (20, 15, 10), 1.1, contents={self.vase: 1}),
            self._seat(self.own_s, (20, 15, 10), 1.1, contents={self.jug: 1})]))
        with patch(CALL, side_effect=_fake_np()):
            self._validate(order.picking_ids)
        self.order = order
        self.picking = order.picking_ids
        self.old = json.loads(self.picking.np_doc_payload)

    def _waybill_order(self, description=None):
        order = self._order_of((self.coaster, 3), (self.vase, 1), (self.jug, 1))
        order.write({
            "np_delivery_kind": "warehouse", "np_city_id": self.city.id, "np_warehouse_id": self.branch.id,
            "np_recipient_last_name": "Шевченко", "np_recipient_first_name": "Тарас",
            "np_recipient_phone": "0671234567", "np_declared_value": 1000,
            "np_doc_description": description})
        order.action_confirm()
        return order

    def test_pasted_line_breaks_go_as_one_space_on_create(self):
        order = self._waybill_order("Посуд\r\nскляний  \n\n крихкий")
        order.write(order._np_seat_write_vals([
            self._seat(self.own_s, (20, 15, 10), 0.4, contents={self.coaster: 3}),
            self._seat(self.own_s, (20, 15, 10), 2.1, contents={self.vase: 1, self.jug: 1})]))
        with patch(CALL, side_effect=_fake_np()):
            self._validate(order.picking_ids)
        self.assertEqual(json.loads(order.picking_ids.np_doc_payload)["Description"], "Посуд скляний крихкий")

    def test_pasted_line_breaks_go_as_one_space_on_update(self):
        def paste(form):
            form.np_doc_description = "Посуд\nскляний\t крихкий"
        _wiz, fake = self._press(paste)
        self.assertEqual(fake.sent["Description"], "Посуд скляний крихкий")

    def test_created_waybill_has_the_goods_of_the_places(self):
        self.assertEqual(self.old["Description"], "Підстаканник, Ваза, Глечик")

    def _press(self, edit):
        with patch(CALL, side_effect=_FakeNp(self.old)):
            form = self._form()
            edit(form)
            wiz = form.save()
        fake = _FakeNp(self.old)
        with patch(CALL, side_effect=fake):
            result = wiz.button_confirm()
        self.assertEqual(result["params"]["type"], "success", result["params"]["message"])
        return wiz, fake

    def test_update_sends_the_description_without_the_removed_place(self):
        def remove_vase(form):
            self.assertFalse(form.np_doc_description_manual)
            form.np_seat_ids.remove(index=1)
            self.assertEqual(form.np_doc_description, "Підстаканник, Глечик")
        _wiz, fake = self._press(remove_vase)
        self.assertEqual(fake.sent["Description"], "Підстаканник, Глечик")
        self.assertEqual(fake.sent["SeatsAmount"], "2")
        self.assertEqual(self.order.np_doc_description, "Підстаканник, Глечик")

    def test_typed_description_goes_unchanged(self):
        def edit(form):
            form.np_doc_description = "Посуд"
            form.np_seat_ids.remove(index=1)
        _wiz, fake = self._press(edit)
        self.assertEqual(fake.sent["Description"], "Посуд")
        self.assertTrue(self.order.np_doc_description_manual)


@tagged("post_install", "-at_install")
class TestNpDescriptionCategory(NpMultiSeatCase):
    """"Description for NP" of the product category: product -> nearest category up -> name."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        Category = cls.env["product.category"]
        cls.root = Category.create({"name": "All test", "np_description": "Товари"})
        cls.dishes = Category.create({"name": "Посуд", "parent_id": cls.root.id, "np_description": "Посуд"})
        cls.cups = Category.create({"name": "Чашки", "parent_id": cls.dishes.id, "np_description": "Чашки"})
        cls.cup = cls.env["product.product"].create({
            "name": "Чашка біла", "type": "consu", "weight": 0.3, "categ_id": cls.cups.id,
            "np_description": "Чашка порцелянова"})

    def _source(self):
        return self.cup.product_tmpl_id._np_description_source()

    def test_order_product_child_parent_root_name(self):
        self.assertEqual(self._source(), ("Чашка порцелянова", "product"))
        self.cup.np_description = "  "
        self.assertEqual(self._source(), ("Чашки", self.cups))
        self.cups.np_description = False
        self.assertEqual(self._source(), ("Посуд", self.dishes))
        self.dishes.np_description = False
        self.assertEqual(self._source(), ("Товари", self.root))
        self.root.np_description = False
        self.assertEqual(self._source(), ("Чашка біла", "name"))

    def test_child_category_wins_over_its_parent(self):
        self.cup.np_description = False
        self.assertEqual(self.cups._np_description_source(), ("Чашки", self.cups))
        self.assertEqual(self.dishes._np_description_source(), ("Посуд", self.dishes))
        self.assertEqual(self._source()[0], "Чашки")

    def test_preview_line(self):
        template = self.cup.product_tmpl_id
        self.assertIn("Чашка порцелянова", template.np_description_preview)
        self.assertIn("own description", template.np_description_preview)
        form = Form(template)
        form.np_description = False
        self.assertIn("Чашки", form.np_description_preview)
        self.assertIn("All test / Посуд / Чашки", form.np_description_preview)
        form.categ_id = self.env["product.category"].create({"name": "Без опису"})
        self.assertIn("from the name of the product", form.np_description_preview)
        self.assertIn("Чашка біла", form.np_description_preview)
        self.assertTrue(template._fields["np_description_preview"].readonly)
        self.assertFalse(template._fields["np_description_preview"].store)

    def test_same_category_description_once_and_by_places(self):
        self.cup.np_description = False
        mug = self.env["product.product"].create({
            "name": "Кухоль", "type": "consu", "weight": 0.4, "categ_id": self.cups.id,
            "np_item_length_cm": 10, "np_item_width_cm": 10, "np_item_height_cm": 10})
        order = self._order_of((self.cup, 1), (mug, 1), (self.vase, 1))
        self.vase.categ_id = self.root
        order.write(order._np_seat_write_vals([
            self._seat(self.own_s, contents={self.cup: 1}), self._seat(self.own_s, contents={mug: 1}),
            self._seat(self.own_s, contents={self.vase: 1})]))
        # cup and mug both give "Чашки": once; the vase takes the root category
        self.assertEqual(self.carrier._np_goods_description(order), "Чашки, Товари")
        order.write(order._np_seat_write_vals([
            self._seat(self.own_s, contents={self.cup: 1}), self._seat(self.own_s, contents={mug: 1})]))
        self.assertEqual(self.carrier._np_goods_description(order), "Чашки")

    def test_category_view_section_after_logistics(self):
        arch = self.env["product.category"].get_views([(False, "form")])["views"]["form"]["arch"]
        self.assertIn('name="np_category"', arch)
        logistics, section = arch.index('name="logistics"'), arch.index('name="np_category_outer"')
        self.assertLess(logistics, section)
        # not inside the group of 'Logistics' / 'Inventory valuation': its own outer group
        between = arch[logistics:section]
        self.assertGreaterEqual(between.count("</group>"), 2)
        self.assertIn("parent category", self.env["product.category"]._fields["np_description"].help)


@tagged("post_install", "-at_install")
class TestNpDescriptionText(NpMultiSeatCase):
    """The text of the window (counter) and the text sent to Nova Poshta (no line breaks)."""

    def test_clean_description(self):
        clean = np_utils.clean_description
        self.assertEqual(clean("Ваза,\r\nГлечик\n\n  чашка\tбіла "), "Ваза, Глечик чашка біла")
        self.assertEqual(clean(None), "")
        self.assertEqual(clean("a " * 80), ("a " * 50).strip())
        self.assertLessEqual(len(clean("x\n" * 200)), const.DESCRIPTION_MAX_LEN)

    def test_counter(self):
        order = self._order_of((self.coaster, 1))
        with self._only_boxes():
            form = self._form(order)
        form.np_doc_description = "Посуд"
        self.assertEqual(form.np_doc_description_counter, "5 / %s" % const.DESCRIPTION_MAX_LEN)

    def test_window_view_textarea_link_and_counter(self):
        arch = self.env["choose.delivery.carrier"].get_views([(False, "form")])["views"]["form"]["arch"]
        self.assertRegex(arch, r'name="np_doc_description"[^>]*widget="text"[^>]*rows="2"')
        self.assertRegex(arch, r'name="action_np_refresh_description"[^>]*invisible="np_view_only or \(np_seats_locked or ')
        self.assertLess(arch.index('name="action_np_refresh_description"'),
                        arch.index('name="np_doc_description_counter"'))
