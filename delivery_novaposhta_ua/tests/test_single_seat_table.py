"""One place in the table 'Places' of the "Add shipping method" window (19.0.1.34.0): row 1 mirrors the
fields of the window, the only place is never removed, the automatic packing after the cargo type
'Documents', 'Recalculate automatically' for one place, the weights of 'What goes to the waybill'.
The API is mocked."""
from unittest.mock import patch

from lxml import etree

from odoo.tests import Form, tagged

from .test_multi_seat import NpMultiSeatCase
from .test_ttn import CALL, _fake_np


@tagged("post_install", "-at_install")
class TestNpSingleSeatTable(NpMultiSeatCase):

    def _window_arch(self, lang=None):
        Wizard = self.env["choose.delivery.carrier"].with_context(lang=lang) if lang else \
            self.env["choose.delivery.carrier"]
        arch = Wizard.get_views([(False, "form")])["views"]["form"]["arch"]
        return etree.fromstring(arch)

    def test_one_place_is_row_one_of_the_table(self):
        order = self._order_of((self.coaster, 3))
        with self._only_boxes():
            form = self._form(order)
            self._fill(form)
        self.assertEqual(len(form.np_seat_ids), 1)
        self.assertFalse(form.np_seat_mode)
        with form.np_seat_ids.edit(0) as row:
            self.assertEqual((row.np_packaging_kind, row.np_package_type_id, row.np_is_manual),
                             ("own", self.own_s, False))
            self.assertEqual((row.np_length_cm, row.np_width_cm, row.np_height_cm), (20, 15, 10))
            self.assertEqual((row.np_goods_weight, row.np_box_weight), (0.3, 0.1))
            self.assertAlmostEqual(row.np_weight, 0.4)
            self.assertEqual(row.np_contents_detail, "Підстаканник × 3\nweight: goods 0.30 + box 0.10 kg")
        self.assertEqual(form.np_seats_total, "Total places: 1, weight 0.4 kg, volume 0.003 m³")
        self.assertEqual(form.np_seat_list_text, "Place 1: 0.400 kg, 20 x 15 x 10 cm")
        wiz = form.save()
        self.assertEqual(wiz.np_seat_ids._np_contents(), {self.coaster: 3})
        wiz._np_save_to_order()
        # one place is kept in the fields of the order, as before: no place records
        self.assertFalse(order.np_seat_ids)
        self.assertEqual((order.np_package_type_id, order.np_total_weight), (self.own_s, 0.4))

    def test_one_place_total_uses_the_minimum_weight(self):
        order = self._order_of((self.coaster, 3))
        with self._only_boxes():
            form = self._form(order)
            self._fill(form)
            with form.np_seat_ids.edit(0) as row:
                row.np_weight = 0.05
        self.assertEqual(form.np_seats_total, "Total places: 1, weight 0.1 kg, volume 0.003 m³")
        self.assertAlmostEqual(form.np_seat_weight, 0.1)
        self.assertEqual(form.np_seat_list_text, "Place 1: 0.100 kg, 20 x 15 x 10 cm")
        self.assertFalse(form.np_seat_warning)
        with form.np_seat_ids.edit(0) as row:
            row.np_weight = 0.0
        self.assertEqual(form.np_seats_total, "Total places: 1, weight 0.1 kg, volume 0.003 m³")
        self.assertIn("The weight of the place is 0 (places: 1)", form.np_seat_warning)

    def test_edit_of_row_one_goes_to_the_fields_and_to_the_rate(self):
        order = self._order_of((self.coaster, 3))
        with self._only_boxes():
            form = self._form(order)
            self._fill(form)
            with form.np_seat_ids.edit(0) as row:
                row.np_package_type_id = self.own_l
            self.assertEqual(form.np_package_type_id, self.own_l)
            self.assertEqual((form.np_length_cm, form.np_width_cm, form.np_height_cm), (30, 20, 10))
            self.assertEqual(form.np_box_weight, 0.2)
            self.assertAlmostEqual(form.np_total_weight, 0.5)
            with form.np_seat_ids.edit(0) as row:
                row.np_weight = 0.7
            self.assertAlmostEqual(form.np_total_weight, 0.7)
            self.assertEqual(form.np_package_type_id, self.own_l)          # the box is kept
            self.assertFalse(form.np_pack_show)                             # changed by hand
            wiz = form.save()
        wiz._np_save_to_order()
        self.assertFalse(order.np_seat_ids)
        self.assertEqual((order.np_package_type_id, order.np_total_weight), (self.own_l, 0.7))
        props = self.carrier._np_price_props(order, order._np_rate_values())
        self.assertEqual((props["SeatsAmount"], props["Weight"]), ("1", "0.700"))

    def test_fields_of_the_window_go_to_row_one(self):
        order = self._order_of((self.coaster, 3))
        with self._only_boxes():
            form = self._form(order)
            form.np_package_type_id = self.own_l          # a field of the one place (as the old tests do)
        with form.np_seat_ids.edit(0) as row:
            self.assertEqual(row.np_package_type_id, self.own_l)
            self.assertEqual((row.np_length_cm, row.np_box_weight), (30, 0.2))
            self.assertAlmostEqual(row.np_weight, 0.5)

    def test_the_only_place_has_no_delete_icon_and_is_never_removed(self):
        arch = self._window_arch()
        delete = arch.xpath("//field[@name='np_seat_ids']/list/control/delete")
        self.assertEqual([node.get("invisible") for node in delete], ["not parent.np_seat_mode"])
        create = arch.xpath("//field[@name='np_seat_ids']/list/control/create")
        self.assertEqual([node.get("invisible") for node in create], ["parent.np_seats_locked"])
        order = self._order_of((self.coaster, 3))
        with self._only_boxes():
            form = self._form(order)
            form.np_seat_ids.remove(0)                   # e.g. by the keyboard: the place comes back
        self.assertEqual(len(form.np_seat_ids), 1)
        self.assertFalse(form.np_seat_mode)
        with form.np_seat_ids.edit(0) as row:
            self.assertEqual((row.np_package_type_id, row.np_is_manual), (self.own_s, False))

    def test_new_place_by_hand_is_empty(self):
        order = self._order_of((self.coaster, 3))
        with self._only_boxes():
            form = self._form(order)
            self._fill(form)
            with form.np_seat_ids.new():                  # '+ Add place', nothing typed
                pass
            self.assertTrue(form.np_seat_mode)
            with form.np_seat_ids.edit(1) as row:
                self.assertFalse(row.np_package_type_id)
                self.assertEqual((row.np_length_cm, row.np_width_cm, row.np_height_cm, row.np_weight),
                                 (0, 0, 0, 0))
                self.assertTrue(row.np_is_manual)
            wiz = form.save()
        first, manual = wiz.np_seat_ids
        self.assertEqual((first.np_package_type_id, first.np_is_manual, first.np_number), (self.own_s, False, 1))
        self.assertEqual((manual.np_package_type_id, manual.np_is_manual, manual.np_number),
                         (self.env["stock.package.type"], True, 2))

    def test_place_by_hand_left_alone_holds_all_the_goods(self):
        order = self._order_of((self.coaster, 3))
        with self._only_boxes():
            form = self._form(order)
            self._fill(form)
            with form.np_seat_ids.new() as row:
                row.np_package_type_id = self.own_l
                row.np_weight = 2.5                       # typed by hand for a place without goods
            form.np_seat_ids.remove(0)                    # the place of the goods is removed
            self.assertEqual(len(form.np_seat_ids), 1)
            self.assertFalse(form.np_seat_mode)
            with form.np_seat_ids.edit(0) as row:
                self.assertFalse(row.np_is_manual)
                self.assertEqual(row.np_goods_weight, 0.3)
                self.assertAlmostEqual(row.np_weight, 0.3 + 0.2)     # goods + box, not the 2.5 typed
            self.assertEqual(form.np_package_type_id, self.own_l)
            self.assertAlmostEqual(form.np_total_weight, 0.5)
            self.assertFalse(form.np_seat_warning)                  # no place by hand any more
            wiz = form.save()
        self.assertEqual(wiz.np_seat_ids._np_contents(), {self.coaster: 3})
        wiz._np_save_to_order()
        self.assertFalse(order.np_seat_ids)
        self.assertEqual((order.np_package_type_id, order.np_goods_weight), (self.own_l, 0.3))
        self.assertAlmostEqual(order.np_total_weight, 0.5)

    def test_parcel_after_documents_packs_again(self):
        self.carrier.np_cargo_type = "Documents"
        order = self._order_of((self.coaster, 3), (self.vase, 1))
        with self._only_boxes():
            form = self._form(order)
            self.assertEqual(form.np_cargo_type, "Documents")
            self.assertFalse(form.np_pack_status)
            form.np_cargo_type = "Parcel"                 # nothing was there: the packing runs
            self.assertEqual(form.np_pack_status, "ok_multi")
            self.assertEqual(len(form.np_seat_ids), 2)
            self.assertTrue(form.np_seat_mode)
            self.assertTrue(form.np_pack_show)
            # untouched automatic places: 'Documents' and back gives them again
            form.np_cargo_type = "Documents"
            form.np_cargo_type = "Parcel"
            self.assertEqual(len(form.np_seat_ids), 2)
            self.assertTrue(form.np_pack_show)
        one = self._order_of((self.coaster, 3))
        with self._only_boxes():
            form = self._form(one)
            form.np_cargo_type = "Parcel"
        self.assertEqual((form.np_pack_status, form.np_package_type_id), ("ok", self.own_s))
        self.assertTrue(form.np_pack_show)
        with form.np_seat_ids.edit(0) as row:
            self.assertEqual(row.np_package_type_id, self.own_s)

    def test_parcel_after_documents_keeps_the_changes_of_the_manager(self):
        order = self._order_of((self.coaster, 3), (self.vase, 1))
        with self._only_boxes():
            form = self._form(order)
            with form.np_seat_ids.edit(1) as row:
                row.np_weight = 3.0                       # changed by hand
            form.np_cargo_type = "Documents"
            form.np_cargo_type = "Parcel"
        self.assertEqual(len(form.np_seat_ids), 2)
        with form.np_seat_ids.edit(1) as row:
            self.assertEqual(row.np_weight, 3.0)
        self.assertFalse(form.np_pack_show)

    def test_recalculate_automatically_with_one_place(self):
        arch = self._window_arch()
        button = arch.xpath("//button[@name='action_np_repack']")[0]
        conditions = [node.get("invisible") or "" for node in [button, *button.iterancestors()]]
        self.assertFalse([c for c in conditions if "np_seat_mode" in c])   # shown for one place too
        order = self._order_of((self.coaster, 3))
        with self._only_boxes():
            form = self._form(order)
            self._fill(form)
            with form.np_seat_ids.edit(0) as row:
                row.np_package_type_id = self.own_l
            wiz = form.save()
            self.assertEqual(wiz.np_package_type_id, self.own_l)
            wiz.action_np_repack()
        self.assertEqual(wiz.np_package_type_id, self.own_s)
        self.assertEqual(len(wiz.np_seat_ids), 1)
        self.assertEqual((wiz.np_seat_ids.np_package_type_id, wiz.np_seat_ids.np_length_cm), (self.own_s, 20))
        self.assertAlmostEqual(wiz.np_seat_ids.np_weight, 0.4)
        self.assertTrue(wiz.np_pack_show)

    def test_waybill_that_cannot_be_changed_has_a_read_only_table(self):
        """19.0.1.52.0: a waybill that cannot be changed (editing off) opens the window in the mode
        'View only': the table of places is read only as a whole, no row is edited or added."""
        order = self._confirmed_order()
        with patch(CALL, side_effect=_fake_np()):
            self._validate(order.picking_ids)
        self.carrier.np_allow_edit = False   # on by default since 19.0.1.52.0
        form = self._form(order)
        self.assertTrue(form.np_seats_locked)
        self.assertTrue(form.np_view_only)
        self.assertEqual(len(form.np_seat_ids), 1)
        with self.assertRaises(AssertionError):
            with form.np_seat_ids.edit(0) as row:
                row.np_weight = 5.0
        with self.assertRaises(AssertionError):
            with form.np_seat_ids.new() as row:
                row.np_weight = 1.0
        self.assertEqual(len(form.np_seat_ids), 1)
        self.assertFalse(form.np_seat_mode)

    def test_weight_of_the_places_has_three_decimals(self):
        order = self._order_of((self.coaster, 2))
        with self._only_boxes(self.own_s):
            form = self._form(order)
            self._fill(form)
            with form.np_seat_ids.edit(0) as row:
                row.np_weight = 0.2
        self.assertEqual(form.np_seat_list_text, "Place 1: 0.200 kg, 20 x 15 x 10 cm")

    def test_box_size_is_not_repeated_after_its_name(self):
        self.own_s.name = "Коробка 20x15x10 см"
        order = self._order_of((self.coaster, 3))
        with self._only_boxes(self.own_s):
            text = order._np_pack_message(order._np_pack_order(self.carrier))
        self.assertIn("all the goods: Коробка 20x15x10 см. Filled", text)
        self.own_s.name = "Коробка S"
        with self._only_boxes(self.own_s):
            text = order._np_pack_message(order._np_pack_order(self.carrier))
        self.assertIn("all the goods: Коробка S 20×15×10 cm. Filled", text)

    def test_ukrainian(self):
        self.env["res.lang"]._activate_lang("uk_UA")
        # np_test has no Ukrainian: the terms of the view and the name of the unit (кг) are loaded here
        self.env["ir.module.module"]._load_module_terms(["uom", "delivery_novaposhta_ua"], ["uk_UA"])
        arch = self._window_arch(lang="uk_UA")
        headers = [node.get("string") for node in arch.xpath("//field[@name='np_seat_ids']/list/field")]
        self.assertIn("Вага, кг", headers)
        self.assertIn("Що всередині", headers)
        order = self._order_of((self.coaster, 3))
        with self._only_boxes():
            form = self._form(order, lang="uk_UA")
            self._fill(form)
        with form.np_seat_ids.edit(0) as row:
            self.assertEqual(row.np_contents_detail.replace("\xa0", " "),
                             "Підстаканник × 3\nвага: товари 0,30 + коробка 0,10 кг")
        self.assertEqual(form.np_seats_total, "Разом місць: 1, вага 0,4 кг, об'єм 0,003 м³")
        self.assertEqual(form.np_seat_list_text, "Місце 1: 0,400 кг, 20 × 15 × 10 см")
        self.assertIn("у яку вміщаються всі товари: Коробка S 20×15×10 см. Заповнення", form.np_pack_message)
