"""Several places in one waybill: the plain rule (np_utils.pack_seats), the places of the order and of
the "Add shipping method" window, OptionsSeat of the rate and of the waybill. The API is mocked."""
import json
from contextlib import contextmanager
from unittest.mock import patch

from odoo.exceptions import UserError
from odoo.tests import Form, tagged

from odoo.addons.delivery_novaposhta_ua.models import np_utils

from .common import NpOrderCase
from .test_rate import _price
from .test_ttn import CALL, NpWaybillCase, _fake_np

seats = np_utils.pack_seats


def item(key, dims, qty=1, separate=False, weight=0.1, box_key=None):
    return {"key": key, "dims": dims, "qty": qty, "separate": separate, "unit_weight": weight,
            "box_key": box_key}


def box(key, dims, group="own", base_weight=0.0, max_weight=0.0):
    return {"key": key, "group": group, "dims": dims, "base_weight": base_weight, "max_weight": max_weight}


CUBE = (10, 10, 10)                          # 1000 cm3
LONG = box("long", (70, 10, 10))             # 7000 cm3: 5 cubes (80 %)
SHORT = box("short", (30, 10, 10))           # 3000 cm3: 2 cubes


@tagged("post_install", "-at_install")
class TestNpPackSeatsRule(NpOrderCase):
    """The rule itself, plain values."""

    def _split(self, res):
        return [sum(q for _k, q in seat["contents"]) for seat in res["seats"]]

    def test_separate_product_and_other_goods(self):
        res = seats([item("vase", CUBE, separate=True), item("a", CUBE, 2)], [LONG, SHORT], "own_first")
        self.assertEqual(res["status"], "ok_multi")
        self.assertEqual([s["separate_key"] for s in res["seats"]], [None, "vase"])   # the other goods first
        self.assertEqual([s["contents"] for s in res["seats"]], [[("a", 2)], [("vase", 1)]])
        self.assertEqual([s["box"]["key"] for s in res["seats"]], ["short", "short"])

    def test_all_goods_packed_separately_get_places_of_their_own(self):
        # changed behaviour: before, the flag on every product meant one box for all of them
        res = seats([item("a", CUBE, 2, True), item("b", CUBE, 1, True)], [LONG], "own_first")
        self.assertEqual(res["status"], "ok_multi")
        self.assertEqual([s["contents"] for s in res["seats"]], [[("a", 2)], [("b", 1)]])
        one = seats([item("a", CUBE, 2, True)], [LONG], "own_first")
        self.assertEqual(one["status"], "ok")

    def test_capacity_split_5_5_2_and_the_smallest_box_of_every_place(self):
        res = seats([item("a", CUBE, 12)], [LONG, SHORT], "own_first")
        self.assertEqual(res["status"], "ok_multi")
        self.assertEqual(self._split(res), [5, 5, 2])
        self.assertEqual([s["box"]["key"] for s in res["seats"]], ["long", "long", "short"])
        self.assertAlmostEqual(res["seats"][0]["fill"], 5000 / 7000)
        self.assertAlmostEqual(res["seats"][2]["fill"], 2000 / 3000)

    def test_lines_are_split_between_places_from_the_biggest_item(self):
        small = (10, 10, 5)
        res = seats([item("s", small, 4), item("c", CUBE, 4)], [LONG], "own_first")
        # cubes first (4 000 cm3), then 3 small ones fill place 1 up to 5 500 cm3; one small goes on
        self.assertEqual([dict(s["contents"]) for s in res["seats"]], [{"c": 4, "s": 3}, {"s": 1}])

    def test_separate_product_split_by_capacity(self):
        res = seats([item("vase", CUBE, 7, True), item("a", CUBE)], [LONG], "own_first")
        self.assertEqual([(s["separate_key"], dict(s["contents"])) for s in res["seats"]],
                         [(None, {"a": 1}), ("vase", {"vase": 5}), ("vase", {"vase": 2})])

    def test_weight_limit_of_a_place_splits(self):
        heavy = box("long", (70, 10, 10), base_weight=0.5)
        res = seats([item("a", CUBE, 4, weight=3.0)], [heavy], "own_first", seat_weight_limit=10.0)
        self.assertEqual(self._split(res), [3, 1])
        self.assertEqual([s["weight"] for s in res["seats"]], [9.5, 3.5])
        self.assertEqual(seats([item("a", CUBE, 4, weight=3.0)], [heavy], "own_first")["status"], "ok")

    def test_item_heavier_than_a_place(self):
        res = seats([item("a", CUBE, weight=12.0)], [LONG], "own_first", seat_weight_limit=10.0)
        self.assertEqual((res["status"], res["reason"], res["problem_keys"]), ("no_fit", "item_too_heavy", ["a"]))

    def test_item_bigger_than_any_box(self):
        res = seats([item("a", CUBE), item("big", (80, 10, 10))], [LONG, SHORT], "own_first")
        self.assertEqual((res["status"], res["reason"], res["problem_keys"]), ("no_fit", "item_too_big", ["big"]))
        self.assertEqual(res["largest"]["key"], "long")

    def test_parcel_locker_takes_one_place_only(self):
        post = box("post", (50, 10, 10))       # within 60 x 40 x 30: 4 cubes
        res = seats([item("a", CUBE, 12)], [post], "own_first", postomat=True)
        self.assertEqual((res["status"], res["needed_seats"], res["seats"]), ("multi_seat_postomat", 3, []))
        self.assertEqual(seats([item("a", CUBE, 2)], [post], "own_first", postomat=True)["status"], "ok")
        # a box bigger than a parcel locker is not a candidate at all
        self.assertEqual(seats([item("a", CUBE, 2)], [LONG], "own_first", postomat=True)["reason"], "item_too_big")

    def test_safety_limit_of_places(self):
        res = seats([item("a", CUBE, 12)], [LONG], "own_first", max_seats=2)
        self.assertEqual((res["status"], res["reason"]), ("no_fit", "too_many_seats"))
        self.assertEqual(seats([item("a", CUBE, 50)], [LONG], "own_first")["status"], "ok_multi")   # 10 places
        self.assertEqual(seats([item("a", CUBE, 51)], [LONG], "own_first")["reason"], "too_many_seats")

    def test_one_place_is_the_box_of_pack_one_seat(self):
        items = [item("a", CUBE, 2, box_key="long")]
        res = seats(items, [LONG, SHORT], "own_first")
        one = np_utils.pack_one_seat(items, [LONG, SHORT], "own_first", product_box_keys=["long"])
        self.assertEqual((res["status"], res["seats"][0]["box"]), ("ok", one["box"]))
        self.assertTrue(res["seats"][0]["from_product_box"])

    def test_no_dimensions_and_no_lines(self):
        self.assertEqual(seats([], [LONG], "own_first")["status"], "no_lines")
        res = seats([item("a", CUBE), item("b", None)], [LONG], "own_first")
        self.assertEqual((res["status"], res["problem_keys"]), ("no_dims", ["b"]))


class NpMultiSeatCase(NpWaybillCase):
    """Products, boxes and window helpers for the places of an order."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        Package, Product = cls.env["stock.package.type"], cls.env["product.product"]
        cls.own_s = Package.create({"name": "Коробка S", "packaging_length": 200, "width": 150, "height": 100,
                                    "base_weight": 0.1})
        cls.own_l = Package.create({"name": "Коробка L", "packaging_length": 300, "width": 200, "height": 100,
                                    "base_weight": 0.2})
        cls.np_m = Package.create({"name": "НП M", "package_carrier_type": "novaposhta", "np_pack_ref": "pk-m",
                                   "packaging_length": 250, "width": 200, "height": 100, "np_autopack": True})
        cls.boxes = cls.own_s | cls.own_l
        cls.coaster = Product.create({"name": "Підстаканник", "type": "consu", "weight": 0.1,
                                      "np_item_length_cm": 10, "np_item_width_cm": 12, "np_item_height_cm": 6})
        cls.vase = Product.create({"name": "Ваза", "type": "consu", "weight": 1.0, "np_pack_separately": True,
                                   "np_item_length_cm": 10, "np_item_width_cm": 10, "np_item_height_cm": 10})
        cls.locker = cls.env["np.warehouse"].create({
            "ref": "pm-9", "name": "Поштомат №9", "city_id": cls.city.id, "kind": "postomat"})

    @contextmanager
    def _only_boxes(self, boxes=None):
        SaleOrder = type(self.env["sale.order"])
        real = SaleOrder._np_pack_boxes
        allowed = self.boxes if boxes is None else boxes
        with patch.object(SaleOrder, "_np_pack_boxes", lambda order, carrier: real(order, carrier) & allowed):
            yield

    def _order_of(self, *lines):
        # the carrier of the window: an order with saved Nova Poshta data is shown as saved
        return self.env["sale.order"].create({
            "partner_id": self.partner.id, "carrier_id": self.carrier.id,
            "order_line": [(0, 0, {"product_id": p.id, "product_uom_qty": q}) for p, q in lines]})

    def _form(self, order, lang=None):
        env = self.env(context=dict(self.env.context, lang=lang)) if lang else self.env
        form = Form(env["choose.delivery.carrier"].with_context(
            default_order_id=order.id, default_carrier_id=self.carrier.id))
        return form

    def _fill(self, form, warehouse=None):
        form.np_city_id = self.city
        form.np_warehouse_id = warehouse or self.branch
        form.np_recipient_last_name = "Шевченко"
        form.np_recipient_first_name = "Тарас"
        form.np_recipient_phone = "0671234567"

    def _split_window(self, lang=None):
        """Saved window of an order with a vase (packed separately) and 3 coasters: two places."""
        order = self._order_of((self.coaster, 3), (self.vase, 1))
        with self._only_boxes():
            form = self._form(order, lang)
            self._fill(form)
            wiz = form.save()
        return order, wiz

    def _seat(self, package=None, dims=(30, 20, 10), weight=1.0, kind="own", contents=None, manual=False):
        package = package or self.env["stock.package.type"]
        return {"packaging_kind": kind, "package": package, "dims_cm": list(dims), "goods_weight": weight,
                "box_weight": 0.0, "weight": weight, "is_manual": manual, "contents": contents or {}}


@tagged("post_install", "-at_install")
class TestNpMultiSeatWindow(NpMultiSeatCase):

    def test_window_splits_the_order(self):
        order, wiz = self._split_window()
        self.assertEqual(wiz.np_pack_status, "ok_multi")
        self.assertTrue(wiz.np_seat_mode)
        self.assertFalse(wiz.np_package_type_id)
        rows = wiz.np_seat_ids
        self.assertEqual(rows.mapped("np_package_type_id"), self.own_s)
        self.assertEqual([r._np_contents() for r in rows], [{self.coaster: 3}, {self.vase: 1}])
        self.assertEqual(rows.mapped("np_number"), [1, 2])
        self.assertFalse(rows.filtered("np_is_manual"))
        self.assertEqual(rows[1].np_contents_text, "Ваза × 1")
        self.assertEqual(wiz.np_pack_message,
                         "The order is split into places automatically: 2. Place 2: «Ваза» is packed separately. "
                         "Place 1: the other goods, filled by volume 72% (2,160 of 3,000 cm³, limit 80%).")
        self.assertTrue(wiz.np_pack_show)
        self.assertFalse(wiz.np_fit_warning)
        self.assertEqual(wiz.np_seat_count, 2)
        self.assertAlmostEqual(wiz.np_seat_weight, 0.4 + 1.1)       # goods and boxes of both places
        # every place with 3 decimals of the weight, as the weight of the waybill (19.0.1.34.0)
        self.assertEqual(wiz.np_seat_list_text,
                         "Place 1: 0.400 kg, 20 x 15 x 10 cm\nPlace 2: 1.100 kg, 20 x 15 x 10 cm")
        self.assertEqual(wiz.np_seats_total, "Total places: 2, weight 1.5 kg, volume 0.006 m³")

    def test_total_counts_the_minimum_weight_of_a_place(self):
        """'Total places' and 'What goes to the waybill' show one weight: a place weighs at least 0.1 kg."""
        _order, wiz = self._split_window()
        form = Form(wiz)
        with form.np_seat_ids.new() as row:
            row.np_weight = 0.0                           # a manual place without a weight
        self.assertEqual(form.np_seats_total, "Total places: 3, weight 1.6 kg, volume 0.006 m³")
        self.assertAlmostEqual(form.np_seat_weight, 0.4 + 1.1 + 0.1)
        self.assertIn("Place 3: 0.100 kg", form.np_seat_list_text)
        self.assertIn("The weight of the place is 0 (places: 3)", form.np_seat_warning)

    def test_messages_in_ukrainian(self):
        self.env["res.lang"]._activate_lang("uk_UA")
        _order, wiz = self._split_window(lang="uk_UA")
        self.assertEqual(wiz.np_pack_message.replace("\xa0", " "),
                         "Замовлення автоматично розбито на місця: 2. Місце 2: «Ваза» пакується окремо. "
                         "Місце 1: решта товарів, заповнення за об'ємом 72% (2 160 з 3 000 см³, ліміт 80%).")
        uk = self.env["sale.order"].with_context(lang="uk_UA")
        with self._only_boxes(self.own_s):
            order = uk.browse(self._order_of((self.coaster, 8)).id)
            text = order._np_pack_message(order._np_pack_order(self.carrier))
        self.assertEqual(text, "Замовлення автоматично розбито на місця: 3. В одну коробку все не вміщається, "
                               "тому товари розкладено по місцях: 3 + 3 + 2. Заповнення місць 72%, 72%, 48% "
                               "(ліміт 80%).")
        with self._only_boxes():
            order = uk.browse(self._order_of((self.coaster, 3), (self.vase, 1)).id)
            text = order._np_pack_message(order._np_pack_order(self.carrier, postomat=True))
        self.assertEqual(text, "Для поштомата потрібне одне місце, а замовленню потрібно місць: 2. Нова пошта "
                               "приймає на поштомат лише одне місце на ТТН. Змініть тип доставки на "
                               "«Відділення» або оберіть одну коробку вручну.")
        form = Form(wiz.with_context(lang="uk_UA"))
        with form.np_seat_ids.new() as row:
            row.np_weight = 2.0
        self.assertEqual(form.np_seat_warning,
                         "Місце 3 додано вручну і не пов'язане з товарами. Введіть коробку або розміри та "
                         "вагу самі. Це лише попередження: ТТН створити можна.")

    def test_item_bigger_than_any_box_is_named(self):
        big = self.env["product.product"].create({
            "name": "Велике", "type": "consu", "np_item_length_cm": 50, "np_item_width_cm": 50,
            "np_item_height_cm": 50})
        with self._only_boxes():
            order = self._order_of((self.coaster, 1), (big, 1))
            res = order._np_pack_order(self.carrier)
            self.assertEqual((res["status"], res["reason"]), ("no_fit", "item_too_big"))
            self.assertTrue(order._np_pack_message(res).startswith("No box fits. Own boxes and Nova Poshta"))
            self.assertTrue(order._np_pack_message(res).endswith("Even one item of «Велике» fits no box."))
            alone = self._order_of((big, 1))          # one product: the text as before, nothing added
            self.assertNotIn("Even one item", alone._np_pack_message(alone._np_pack_order(self.carrier)))

    def test_parcel_locker_gets_no_places(self):
        order = self._order_of((self.coaster, 3), (self.vase, 1))
        with self._only_boxes():
            form = self._form(order)
            form.np_delivery_kind = "postomat"
        self.assertEqual(form.np_pack_status, "multi_seat_postomat")
        self.assertFalse(form.np_package_type_id)
        # one place: the table shows it as row 1 (the fields of the window), no places of its own
        self.assertEqual(len(form.np_seat_ids), 1)
        self.assertFalse(form.np_seat_mode)
        with form.np_seat_ids.edit(0) as row:
            self.assertFalse(row.np_package_type_id)
            self.assertFalse(row.np_is_manual)
        self.assertTrue(form.np_pack_show)

    def test_destination_change_repacks_an_untouched_table_only(self):
        order = self._order_of((self.coaster, 3), (self.vase, 1))
        with self._only_boxes():
            form = self._form(order)
            self.assertEqual(len(form.np_seat_ids), 2)
            form.np_delivery_kind = "postomat"
            self.assertEqual(len(form.np_seat_ids), 1)               # one place: row 1 of the table
            self.assertFalse(form.np_seat_mode)
            form.np_delivery_kind = "warehouse"
            self.assertEqual(len(form.np_seat_ids), 2)
            with form.np_seat_ids.edit(0) as row:
                row.np_weight = 3.0
            self.assertFalse(form.np_pack_show)
            form.np_delivery_kind = "postomat"                    # changed by hand: kept
            self.assertEqual(len(form.np_seat_ids), 2)
            self.assertEqual(form.np_pack_status, "ok_multi")

    def test_add_place_by_hand_then_save(self):
        order = self._order_of((self.coaster, 3))
        with self._only_boxes():
            form = self._form(order)
            self._fill(form)
            self.assertEqual(form.np_pack_status, "ok")
            self.assertFalse(form.np_seat_mode)
            self.assertEqual(len(form.np_seat_ids), 1)               # the one place is row 1
            with form.np_seat_ids.edit(0) as row:
                self.assertEqual((row.np_package_type_id, row.np_is_manual), (self.own_s, False))
            with form.np_seat_ids.new() as row:                 # '+ Add place'
                row.np_weight = 2.5
            self.assertTrue(form.np_seat_mode)
            self.assertEqual(len(form.np_seat_ids), 2)
            self.assertIn("Place 2 was added by hand", form.np_seat_warning)
            wiz = form.save()
        first, manual = wiz.np_seat_ids
        self.assertEqual((first.np_package_type_id, first.np_is_manual), (self.own_s, False))
        self.assertEqual(first._np_contents(), {self.coaster: 3})
        self.assertAlmostEqual(first.np_weight, 0.4)
        self.assertEqual((manual.np_is_manual, manual.np_weight, manual._np_contents()), (True, 2.5, {}))
        wiz._np_save_to_order()
        self.assertEqual(len(order.np_seat_ids), 2)
        self.assertEqual(order.np_package_type_id, self.own_s)             # place 1
        self.assertAlmostEqual(order.np_total_weight, 2.9)                  # total of the places
        self.assertEqual(order.np_seat_ids[0].line_ids.product_id, self.coaster)
        self.assertFalse(order.np_seat_ids[1].line_ids)
        props = self.carrier._np_price_props(order, order._np_rate_values())
        self.assertEqual(props["SeatsAmount"], "2")
        self.assertEqual([s["weight"] for s in props["OptionsSeat"]], ["0.400", "2.500"])
        self.assertEqual(props["Weight"], "2.900")
        self.assertNotIn("volumetricLength", props["OptionsSeat"][1])        # no size typed for it

    def test_reopen_shows_the_saved_places_with_the_changes(self):
        order, wiz = self._split_window()
        form = Form(wiz)
        with form.np_seat_ids.edit(1) as row:
            row.np_weight = 4.0
        form.save()._np_save_to_order()
        with self._only_boxes():
            form = self._form(order)
        self.assertFalse(form.np_pack_status)                 # not packed again
        self.assertTrue(form.np_seat_mode)
        self.assertFalse(form.np_pack_show)
        self.assertEqual(form.save().np_seat_ids.mapped("np_weight"), [0.4, 4.0])

    def test_remove_places_down_to_one(self):
        order, wiz = self._split_window()
        wiz._np_save_to_order()
        self.assertEqual(len(order.np_seat_ids), 2)
        with self._only_boxes():
            form = self._form(order)
        form.np_seat_ids.remove(1)
        with form.np_seat_ids.edit(0) as row:
            row.np_package_type_id = self.own_l
        self.assertEqual(len(form.np_seat_ids), 1)
        # one row is one place (19.0.1.34.0): it holds all the goods now, 3 coasters and the vase
        self.assertFalse(form.np_seat_mode)
        self.assertEqual((form.np_package_type_id, form.np_total_weight), (self.own_l, 1.5))
        form.save()._np_save_to_order()
        # one place: no place records, the fields of the order are that place
        self.assertFalse(order.np_seat_ids)
        self.assertEqual(order.np_package_type_id, self.own_l)
        self.assertEqual((order.np_length_cm, order.np_width_cm, order.np_height_cm), (30, 20, 10))
        self.assertAlmostEqual(order.np_total_weight, 0.3 + 1.0 + 0.2)
        self.assertAlmostEqual(order.np_goods_weight, 0.3 + 1.0)
        props = self.carrier._np_price_props(order, order._np_rate_values())
        self.assertEqual((props["SeatsAmount"], len(props["OptionsSeat"])), ("1", 1))
        # all rows removed: back to the box fields
        with self._only_boxes():
            form = self._form(order)
        self.assertFalse(form.np_seat_mode)
        self.assertEqual(form.np_package_type_id, self.own_l)

    def test_recalculate_drops_the_changes(self):
        _order, wiz = self._split_window()
        form = Form(wiz)
        with form.np_seat_ids.new() as row:
            row.np_weight = 2.0
        wiz = form.save()
        self.assertEqual(len(wiz.np_seat_ids), 3)
        with self._only_boxes():
            action = wiz.action_np_repack()
        self.assertEqual((action["res_model"], action["res_id"]), (wiz._name, wiz.id))
        self.assertEqual(len(wiz.np_seat_ids), 2)
        self.assertFalse(wiz.np_seat_ids.filtered("np_is_manual"))
        self.assertTrue(wiz.np_pack_show)

    def test_old_order_without_place_records(self):
        order = self._confirmed_order()
        order.write({"np_package_type_id": self.box.id, "np_packaging_kind": "own",
                     "np_length_cm": 30, "np_width_cm": 20, "np_height_cm": 10})
        self.assertFalse(order.np_seat_ids)
        vals = order._np_rate_values()
        self.assertIsNone(vals["seats"])
        props = self.carrier._np_price_props(order, vals)
        self.assertEqual((props["SeatsAmount"], props["Weight"]), ("1", "4.600"))
        self.assertEqual(props["OptionsSeat"], [{"weight": "4.600", "volumetricLength": "30",
                                                 "volumetricWidth": "20", "volumetricHeight": "10",
                                                 "volumetricVolume": "0.006000"}])
        form = self._form(order)
        self.assertFalse(form.np_seat_mode)
        self.assertEqual(form.np_package_type_id, self.box)

    def test_documents_keep_one_place(self):
        order, wiz = self._split_window()
        form = Form(wiz)
        form.np_cargo_type = "Documents"
        self.assertIn("Several places are only for the cargo types 'Parcels and cargo' and 'Pallets'",
                      form.np_seat_warning)
        self.assertFalse(form.np_package_type_id)                       # documents have no box
        self.assertEqual(form.np_seat_count, 1)
        form.save()._np_save_to_order()
        self.assertFalse(order.np_seat_ids)
        self.assertEqual(order.np_cargo_type, "Documents")

    def test_pallets_start_with_one_place_of_the_goods_weight(self):
        order, wiz = self._split_window()
        form = Form(wiz)
        form.np_cargo_type = "Pallet"
        self.assertFalse(form.np_seat_mode)
        self.assertEqual(len(form.np_seat_ids), 1)
        self.assertFalse(form.np_package_type_id)
        self.assertEqual((form.np_length_cm, form.np_width_cm, form.np_height_cm, form.np_box_weight),
                         (0.0, 0.0, 0.0, 0.0))
        self.assertAlmostEqual(form.np_total_weight, form.np_goods_weight)
        self.assertFalse(form.np_seat_warning)

    def test_second_place_at_a_parcel_locker_is_refused(self):
        order, wiz = self._split_window()
        form = Form(wiz)
        with form.np_seat_ids.edit(0) as row:
            row.np_weight = 1.0                # changed by hand: the places stay at a parcel locker
        form.np_delivery_kind = "postomat"
        form.np_warehouse_id = self.locker
        self.assertIn("A parcel locker takes one place", form.np_cargo_warning)
        wiz = form.save()
        with patch(CALL) as call, self.assertRaisesRegex(UserError, "A parcel locker takes one place"):
            wiz.button_confirm()
        call.assert_not_called()
        with self.assertRaisesRegex(UserError, "A parcel locker takes one place"):
            wiz.update_price()
        # the same rule stops the waybill (sale.order._np_send_blockers)
        order.write(order._np_seat_write_vals([self._seat(self.own_s), self._seat(self.own_s)]))
        order.write({"np_delivery_kind": "postomat", "np_warehouse_id": self.locker.id})
        self.assertTrue(any("A parcel locker takes one place" in m for m in order._np_send_blockers()))

    def test_weight_of_every_place_is_checked(self):
        order = self._order_of((self.coaster, 1))
        order.write({"np_delivery_kind": "warehouse", "np_warehouse_id": self.branch.id})
        order.write(order._np_seat_write_vals([self._seat(weight=6.0), self._seat(weight=1.0)]))
        self.assertEqual(order._np_weight_warning(),
                         "Place 1: weight 6.00 kg is above the limit of one place of the branch (5.00 kg).")
        order.write(order._np_seat_write_vals([self._seat(weight=4.0) for _i in range(8)]))
        self.assertEqual(order._np_weight_warning(),
                         "Total weight 32.00 kg is above the limit of the branch (30.00 kg).")

    def test_the_limit_of_one_place_of_the_branch_splits(self):
        self.vase.weight = 1.5
        order = self._order_of((self.vase, 4))                    # 6 kg of vases, 5 kg a place
        with self._only_boxes(self.own_l):
            res = order._np_pack_order(self.carrier, warehouse=self.branch)
            self.assertEqual([sum(s["contents"].values()) for s in res["seats"]], [3, 1])
            self.assertEqual(res["seat_limit_kg"], 5)
            self.assertEqual(order._np_pack_order(self.carrier)["status"], "ok")
            self.vase.weight = 6.0
            res = order._np_pack_order(self.carrier, warehouse=self.branch)
        self.assertEqual((res["status"], res["reason"]), ("no_fit", "item_too_heavy"))
        self.assertEqual(order._np_pack_message(res),
                         "No box chosen: one item of «Ваза» with a box is heavier than one place may be (5 kg).")


@tagged("post_install", "-at_install")
class TestNpMultiSeatWaybill(NpMultiSeatCase):

    def _two_places(self, order):
        order.write(order._np_seat_write_vals([
            self._seat(self.own_s, (20, 15, 10), 0.4, contents={self.coaster: 3}),
            self._seat(self.np_m, (25, 20, 10), 1.1, kind="np", contents={self.vase: 1})]))

    def test_rate_sends_every_place(self):
        order = self._confirmed_order()
        self._two_places(order)
        with patch(CALL, return_value=_price()) as call:
            res = self.carrier.rate_shipment(order)
        self.assertTrue(res["success"])
        props = call.call_args.args[3]
        self.assertEqual((props["SeatsAmount"], props["Weight"]), ("2", "1.500"))
        self.assertEqual(props["OptionsSeat"], [
            {"weight": "0.400", "volumetricLength": "20", "volumetricWidth": "15", "volumetricHeight": "10",
             "volumetricVolume": "0.003000"},
            {"weight": "1.100", "volumetricLength": "25", "volumetricWidth": "20", "volumetricHeight": "10",
             "volumetricVolume": "0.005000", "packRef": "pk-m"}])

    def test_other_cargo_types_send_one_place(self):
        order = self._confirmed_order()
        self._two_places(order)
        for cargo in ("TiresWheels", "Documents"):
            order.np_cargo_type = cargo
            props = self.carrier._np_price_props(order, order._np_rate_values())
            self.assertEqual((props["SeatsAmount"], len(props["OptionsSeat"])), ("1", 1), cargo)
            self.assertNotIn("packRef", props["OptionsSeat"][0])

    def test_pallets_send_every_place_without_pack_ref(self):
        order = self._confirmed_order()
        self._two_places(order)
        for cargo in ("Pallet",):
            order.np_cargo_type = cargo
            props = self.carrier._np_price_props(order, order._np_rate_values())
            self.assertEqual((props["SeatsAmount"], props["Weight"], props["CargoType"]), ("2", "1.500", cargo))
            self.assertFalse(any("packRef" in seat for seat in props["OptionsSeat"]), cargo)

    def test_waybill_of_two_places(self):
        order = self._confirmed_order()
        self._two_places(order)
        picking = order.picking_ids
        with patch(CALL, side_effect=_fake_np()) as call:
            self._validate(picking)
        props = next(c.args[3] for c in call.call_args_list if c.args[1:3] == ("InternetDocument", "save"))
        self.assertEqual((props["SeatsAmount"], props["Weight"], len(props["OptionsSeat"])), ("2", "1.500", 2))
        self.assertEqual(json.loads(picking.np_doc_payload)["SeatsAmount"], "2")
        self.assertFalse(picking._np_order_waybill_diff())
        # editing off: the places are locked; on: the waybill of several places is changed by update
        self.carrier.np_allow_edit = False   # on by default since 19.0.1.52.0
        form = self._form(order)
        self.assertTrue(form.np_seats_locked)
        self.assertEqual(len(form.np_seat_ids), 2)
        self.carrier.np_allow_edit = True
        self.assertEqual(picking._np_edit_problems(), ([], []))
        self.assertFalse(self._form(order).np_seats_locked)

    def test_order_differs_from_the_waybill_by_places(self):
        order = self._confirmed_order()
        picking = order.picking_ids
        with patch(CALL, side_effect=_fake_np()):
            self._validate(picking)
        self.assertFalse(picking._np_order_waybill_diff())
        self._two_places(order)
        rows = {row["key"]: row for row in picking._np_order_waybill_diff()}
        self.assertIn("Place 2:", rows["package"]["order"])
        self.assertNotIn("Place", rows["package"]["waybill"])

    def test_single_place_waybill_locks_the_number_of_places(self):
        order = self._confirmed_order()
        with patch(CALL, side_effect=_fake_np()):
            self._validate(order.picking_ids)
        self.carrier.np_allow_edit = False   # on by default since 19.0.1.52.0
        form = self._form(order)
        self.assertTrue(form.np_seats_locked)
        self.assertFalse(form.np_seat_mode)
        wiz = form.save()
        with patch.object(type(wiz), "_np_pack_values", side_effect=AssertionError("must not repack")):
            wiz.action_np_repack()
