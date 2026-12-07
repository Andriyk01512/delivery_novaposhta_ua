"""Several kinds of tires and wheels in one waybill (19.0.1.50.0): the table 'Tires and wheels' of the window
and of the order, CargoDetails of the rate and of the waybill, the weight of the directory, the hints, the
comparison of the order with the waybill and the migration of the old pair (kind + quantity). API mocked."""
from unittest.mock import patch

from lxml import etree

from odoo.exceptions import UserError
from odoo.tests import tagged

from .test_cargo import TestNpCargo
from .test_payers import PRICE
from .test_ttn import CALL, NpWaybillCase, _fake_np



@tagged("post_install", "-at_install")
class TestNpTiresDetails(NpWaybillCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        Kinds = cls.env["np.tires.wheels"]
        cls.tyre = Kinds.create({"ref": "cd-1", "name": "Шина легкова R 15-17", "weight": 9.5, "kind": "Tires"})
        cls.wheel = Kinds.create({"ref": "cd-2", "name": "Диск легковий R 15-17", "weight": 8.0, "kind": "Wheels"})
        cls.short = Kinds.create({"ref": "tw02", "name": "R14", "weight": 0.0, "kind": "Tires"})

    _form = TestNpCargo._form
    _fill = TestNpCargo._fill
    _confirm = TestNpCargo._confirm
    _rate_props = TestNpCargo._rate_props

    def _tires_form(self, *rows, order=None):
        """The window of 'Tires and wheels' with these rows (kind, quantity); the first row is the one the
        window starts with."""
        form = self._fill(self._form(order))
        form.np_cargo_type = "TiresWheels"
        for index, (kind, amount) in enumerate(rows):
            with (form.np_cargo_detail_ids.edit(0) if index == 0 else form.np_cargo_detail_ids.new()) as row:
                row.np_tires_wheels_id = kind
                row.np_amount = amount
        return form

    def _save_props(self, np_call):
        return next(c.args[3] for c in np_call.call_args_list if c.args[1:3] == ("InternetDocument", "save"))

    def _tires_order(self, *rows):
        order = self._confirmed_order()
        order.write(dict(order._np_cargo_detail_write_vals([{"kind": k, "amount": a} for k, a in rows]),
                         np_cargo_type="TiresWheels"))
        return order

    # ---- the table ----
    def test_switch_to_tires_gives_one_empty_row_of_one_piece(self):
        form = self._fill(self._form())
        form.np_cargo_type = "TiresWheels"
        self.assertEqual(len(form.np_cargo_detail_ids), 1)
        with form.np_cargo_detail_ids.edit(0) as row:
            self.assertFalse(row.np_tires_wheels_id)
            self.assertEqual(row.np_amount, 1)
        self.assertIn("Row 1: choose the kind.", form.np_cargo_warning)
        self.assertFalse(form.np_cargo_details_text)          # the weight of the waybill shows "—"

    def test_two_kinds_go_to_the_rate_the_order_and_the_waybill(self):
        order = self._order()
        form = self._tires_form((self.tyre, 4), (self.wheel, 2), order=order)
        self.assertAlmostEqual(form.np_total_weight, 9.5 * 4 + 8.0 * 2)
        self.assertEqual(form.np_cargo_details_text, "Шина легкова R 15-17 × 4\nДиск легковий R 15-17 × 2")
        wiz = form.save()
        props = self._rate_props(wiz)
        details = [{"CargoDescription": "cd-1", "Amount": "4"}, {"CargoDescription": "cd-2", "Amount": "2"}]
        self.assertEqual(props["CargoDetails"], details)
        self.assertEqual(props["OptionsSeat"], [{"weight": "54.000"}])
        self._confirm(wiz)
        self.assertEqual([(r.np_tires_wheels_id, r.np_amount) for r in order.np_cargo_detail_ids],
                         [(self.tyre, 4), (self.wheel, 2)])
        order.np_recipient_phone = "0671234567"
        order.action_confirm()
        with patch(CALL, side_effect=_fake_np()) as np_call:
            self._validate(order.picking_ids)
        props = self._save_props(np_call)
        self.assertEqual((props["CargoType"], props["CargoDetails"], props["Weight"]), ("TiresWheels", details, "54.000"))

    def test_same_kind_twice_is_one_item_with_the_quantities_added_up(self):
        form = self._tires_form((self.tyre, 4), (self.tyre, 2))
        self.assertIn("is given several times", form.np_cargo_warning)
        self.assertEqual(form.np_cargo_details_text, "Шина легкова R 15-17 × 6")
        props = self._rate_props(form.save())
        self.assertEqual(props["CargoDetails"], [{"CargoDescription": "cd-1", "Amount": "6"}])

    def test_hints_of_the_rows(self):
        form = self._tires_form((self.tyre, 0))
        self.assertIn("Row 1: enter the quantity.", form.np_cargo_warning)
        form.np_cargo_detail_ids.remove(index=0)
        self.assertIn("add a kind and the quantity", form.np_cargo_warning)
        with form.np_cargo_detail_ids.new() as row:
            row.np_tires_wheels_id = self.tyre
        self.assertNotIn("Row 1", form.np_cargo_warning or "")
        # checked on the real API 03.12.2026: no hint "the rules are not verified" for tires any more
        self.assertFalse(form.np_cargo_warning)

    def test_unknown_weight_of_a_kind_uses_the_goods_weight(self):
        order = self._order()
        form = self._tires_form((self.short, 4), (self.wheel, 2), order=order)
        self.assertAlmostEqual(form.np_total_weight, order._np_goods_weight(self.carrier))
        self.assertIn("weight of the kind is unknown in the directory (R14: tire)", form.np_cargo_warning)
        self.assertEqual(form.np_cargo_details_text, "R14: tire × 4\nДиск легковий R 15-17 × 2")

    def test_incomplete_rows_block_add_and_the_waybill(self):
        wiz = self._tires_form((self.tyre, 0)).save()
        with patch(CALL, return_value=PRICE), self.assertRaisesRegex(UserError, "Tires and wheels"):
            wiz.button_confirm()
        for rows in ((), ((self.tyre, 0),), ((self.tyre, 4), (self.env["np.tires.wheels"], 1))):
            order = self._tires_order(*rows)
            with patch(CALL, side_effect=_fake_np()) as np_call, \
                    self.assertRaisesRegex(UserError, "Tires and wheels"):
                self._validate(order.picking_ids)
            self.assertFalse(np_call.called)

    def test_other_type_drops_the_rows_on_add_and_back_keeps_them_in_the_window(self):
        order = self._order()
        form = self._tires_form((self.tyre, 4), (self.wheel, 2), order=order)
        form.np_cargo_type = "Pallet"
        form.np_cargo_type = "TiresWheels"
        self.assertEqual(len(form.np_cargo_detail_ids), 2)
        form.np_cargo_type = "Parcel"
        wiz = form.save()
        self.assertNotIn("CargoDetails", self._rate_props(wiz))
        self._confirm(wiz)
        self.assertFalse(order.np_cargo_detail_ids)

    def test_rows_built_by_the_program_are_shown_and_copied(self):
        """Step 3 will fill the rows from the order lines: plain values give the rows of the order."""
        order = self._order()
        order.write(dict(order._np_cargo_detail_write_vals([{"kind": self.wheel, "amount": 4}]),
                         carrier_id=self.carrier.id, np_cargo_type="TiresWheels", np_city_id=self.city.id, np_delivery_kind="warehouse",
                         np_warehouse_id=self.branch.id, np_recipient_last_name="Шевченко"))
        form = self._form(order)
        self.assertEqual(form.np_cargo_details_text, "Диск легковий R 15-17 × 4")
        copy = order.copy()
        self.assertEqual([(r.np_tires_wheels_id, r.np_amount) for r in copy.np_cargo_detail_ids], [(self.wheel, 4)])

    # ---- the waybill ----
    def test_order_and_waybill_compare_the_kinds_and_the_waybill_is_editable(self):
        self.carrier.np_allow_edit = True
        order = self._tires_order((self.tyre, 4))
        with patch(CALL, side_effect=_fake_np()):
            self._validate(order.picking_ids)
        picking = order.picking_ids
        self.assertNotIn("cargo_details", [row["key"] for row in picking._np_order_waybill_diff()])
        order.write(order._np_cargo_detail_write_vals([{"kind": self.tyre, "amount": 4},
                                                       {"kind": self.wheel, "amount": 2}]))
        row = next(r for r in picking._np_order_waybill_diff() if r["key"] == "cargo_details")
        self.assertEqual((row["order"], row["waybill"], row["transferable"]),
                         ("Шина легкова R 15-17 × 4, Диск легковий R 15-17 × 2", "Шина легкова R 15-17 × 4", True))
        self.assertEqual(picking._np_edit_problems(), ([], []))   # 19.0.1.53.0: tires are changed by update

    # ---- migration of the old pair ----

    # ---- views ----
    def test_table_in_the_window_and_on_the_order_tab(self):
        arch = etree.fromstring(self.env["choose.delivery.carrier"].get_views([(False, "form")])["views"]["form"]["arch"])
        table = arch.xpath("//div[@name='np_tires']//field[@name='np_cargo_detail_ids']/list")[0]
        self.assertEqual(table.get("editable"), "bottom")
        self.assertEqual(table.xpath(".//create")[0].get("string"), "+ Add kind")
        self.assertEqual([f.get("name") for f in table.xpath("field") if f.get("column_invisible") != "1"],
                         ["np_tires_wheels_id", "np_amount"])
        order = etree.fromstring(self.env["sale.order"].get_views([(False, "form")])["views"]["form"]["arch"])
        tab = order.xpath("//page[@name='novaposhta']//field[@name='np_cargo_detail_ids']")[0]
        self.assertEqual(tab.get("invisible"), "np_cargo_type != 'TiresWheels'")
        self.assertEqual([f.get("name") for f in tab.xpath("list/field")], ["np_tires_wheels_id", "np_amount"])
