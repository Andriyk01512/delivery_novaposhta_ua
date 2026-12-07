"""Four cargo types as in the Nova Poshta account: one item 'Parcels and cargo', places of pallets without
boxes, the layout of the window and of the order tab by the type, the empty size of a place (widget
np_float_blank). The API is mocked."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from lxml import etree

from odoo.tests import tagged
from odoo.tools.safe_eval import safe_eval

from .test_multi_seat import NpMultiSeatCase
from .test_payers import PRICE
from .test_ttn import CALL

MODULE_DIR = Path(__file__).resolve().parents[1]


@tagged("post_install", "-at_install")
class TestNpCargoLayout(NpMultiSeatCase):

    def _window(self, *lines):
        order = self._order_of(*(lines or ((self.coaster, 3),)))
        with self._only_boxes():
            form = self._form(order)
            self._fill(form)
        return order, form

    def _rate_props(self, wiz):
        with patch(CALL, return_value=PRICE) as call:
            wiz._get_delivery_rate()
        return call.call_args.args[3]

    def _arch(self, model):
        return etree.fromstring(self.env[model].get_views([(False, "form")])["views"]["form"]["arch"])

    # ---- pallets: places of weight and size, no box ----
    def test_two_pallets_go_as_two_places_without_boxes(self):
        order, form = self._window()
        form.np_cargo_type = "Pallet"
        with form.np_seat_ids.edit(0) as row:
            row.np_weight = 280
            row.np_length_cm, row.np_width_cm, row.np_height_cm = 120, 80, 170
        self.assertAlmostEqual(form.np_total_weight, 280)
        with form.np_seat_ids.new() as row:
            row.np_weight = 280
            row.np_length_cm, row.np_width_cm, row.np_height_cm = 120, 80, 170
        self.assertTrue(form.np_seat_mode)
        self.assertFalse(form.np_seat_warning)                     # a pallet is never "added by hand"
        self.assertEqual(form.np_seats_total, "Total places: 2, weight 560 kg, volume 3.264 m³")
        self.assertEqual(form.np_seat_list_text,
                         "Place 1: 280.000 kg, 120 x 80 x 170 cm\nPlace 2: 280.000 kg, 120 x 80 x 170 cm")
        self.assertFalse(form.np_fit_warning)
        wiz = form.save()
        props = self._rate_props(wiz)
        self.assertEqual((props["CargoType"], props["SeatsAmount"], props["Weight"]), ("Pallet", "2", "560.000"))
        self.assertFalse(any("packRef" in seat for seat in props["OptionsSeat"]))
        wiz._np_save_to_order()
        self.assertEqual(len(order.np_seat_ids), 2)
        self.assertFalse(order.np_seat_ids.mapped("np_package_type_id"))
        self.assertEqual(order.np_total_weight, 560)

    def test_pallet_weight_typed_in_the_only_row_is_kept(self):
        _order, form = self._window()
        form.np_cargo_type = "Pallet"
        goods = form.np_goods_weight
        with form.np_seat_ids.edit(0) as row:
            row.np_weight = 300
        self.assertAlmostEqual(form.np_total_weight, 300)
        self.assertAlmostEqual(form.np_goods_weight, goods)
        with form.np_seat_ids.edit(0) as row:
            self.assertAlmostEqual(row.np_weight, 300)

    def test_back_to_parcels_after_pallets_packs_again(self):
        _order, form = self._window()
        self.assertEqual(form.np_package_type_id, self.own_s)
        form.np_cargo_type = "Pallet"
        self.assertFalse(form.np_package_type_id)
        form.np_cargo_type = "Parcel"
        self.assertEqual(form.np_package_type_id, self.own_s)

    def test_parcels_switch_to_pallets_drops_the_places_of_boxes(self):
        order = self._order_of((self.coaster, 3), (self.vase, 1))
        with self._only_boxes():
            form = self._form(order)
            self._fill(form)
        self.assertTrue(form.np_seat_mode)
        form.np_cargo_type = "Pallet"
        self.assertFalse(form.np_seat_mode)
        self.assertEqual(len(form.np_seat_ids), 1)
        with form.np_seat_ids.edit(0) as row:
            self.assertFalse(row.np_package_type_id)
            self.assertEqual((row.np_length_cm, row.np_width_cm, row.np_height_cm), (0, 0, 0))

    # ---- documents: one place, the size only from a parcel locker ----
    def test_documents_place_without_size(self):
        _order, form = self._window()
        form.np_cargo_type = "Documents"
        self.assertEqual(form.np_seat_list_text, "Place 1: 0.500 kg, dimensions not set")
        self.assertFalse(form.np_seats_total)

    # ---- the views ----
    def test_window_layout_by_the_cargo_type(self):
        arch = self._arch("choose.delivery.carrier")
        group = arch.xpath("//group[@name='np_parcel']")[0]
        self.assertEqual(group.get("string"), "Shipment")
        self.assertFalse(group.xpath(".//field[@name='np_package_type_id'][not(ancestor::div[@name='np_single_place_fields'])]"))
        self.assertEqual(arch.xpath("//div[@name='np_seats']")[0].get("invisible"),
                         "np_cargo_type not in ('Parcel', 'Pallet')")
        table = arch.xpath("//field[@name='np_seat_ids']/list")[0]
        for name in ("np_packaging_kind", "np_package_type_id", "np_contents_detail"):
            self.assertEqual(table.xpath("field[@name='%s']" % name)[0].get("column_invisible"),
                             "parent.np_cargo_type == 'Pallet'", name)
        self.assertEqual(table.xpath("field[@name='np_volume']")[0].get("column_invisible"),
                         "parent.np_cargo_type != 'Pallet'")
        for name in ("np_length_cm", "np_width_cm", "np_height_cm"):
            self.assertEqual(table.xpath("field[@name='%s']" % name)[0].get("widget"), "np_float_blank")
            size = arch.xpath("//div[@name='np_doc_size']//field[@name='%s']" % name)[0]
            self.assertEqual(size.get("widget"), "np_float_blank")
        self.assertEqual(arch.xpath("//div[@name='np_doc_size']")[0].get("invisible"),
                         "np_cargo_type != 'Documents' or not np_from_postomat")
        self.assertIn("np_length_cm and np_width_cm and np_height_cm",
                      arch.xpath("//div[@name='np_doc_size_missing']")[0].get("invisible"))
        self.assertEqual(arch.xpath("//div[@name='np_tires']")[0].get("invisible"), "np_cargo_type != 'TiresWheels'")
        self.assertEqual(arch.xpath("//div[@name='np_documents_hint']")[0].get("invisible"),
                         "not np_show_hints or np_cargo_type != 'Documents'")
        # the old column of one place is not shown for any type (only the hidden copy for the server)
        for name in ("np_goods_weight", "np_box_weight", "np_total_weight"):
            fields = arch.xpath("//group[@name='np_parcel']//field[@name='%s']" % name)
            self.assertTrue(all(f.getparent().get("name") == "np_single_place_fields" for f in fields), name)

    def test_pallet_columns_as_the_mockup(self):
        """No. / Weight / L / W / H / Volume for pallets; parcels keep Weight after the size."""
        table = self._arch("choose.delivery.carrier").xpath("//field[@name='np_seat_ids']/list")[0]
        def shown(cargo):
            names = []
            for node in table.xpath("field"):
                rule = node.get("column_invisible") or ""
                hidden = bool(rule) and safe_eval(rule, {"parent": SimpleNamespace(np_cargo_type=cargo)})
                if not hidden:
                    names.append(node.get("name"))
            return names
        self.assertEqual(shown("Pallet"), ["np_number", "np_weight", "np_length_cm", "np_width_cm",
                                           "np_height_cm", "np_volume"])
        self.assertEqual(shown("Parcel"), ["np_number", "np_packaging_kind", "np_package_type_id", "np_length_cm",
                                           "np_width_cm", "np_height_cm", "np_weight", "np_contents_detail"])

    def test_document_size_is_one_compact_line(self):
        row = self._arch("choose.delivery.carrier").xpath("//div[@name='np_doc_size_row']")[0]
        for name in ("np_length_cm", "np_width_cm", "np_height_cm"):
            self.assertIn("o_input_6ch", row.xpath("field[@name='%s']" % name)[0].get("class"))
        self.assertIn("d-flex", row.get("class"))

    def test_order_tab_layout_by_the_cargo_type(self):
        arch = self._arch("sale.order")
        tab = arch.xpath("//page[@name='novaposhta']")[0]
        self.assertEqual(tab.xpath(".//group[@name='np_parcel']")[0].get("string"), "Shipment")
        for name in ("np_packaging_kind", "np_package_type_id"):
            self.assertEqual(tab.xpath(".//group[@name='np_parcel']/field[@name='%s']" % name)[0].get("invisible"),
                             "np_cargo_type not in ('Parcel', False)", name)
        self.assertEqual(tab.xpath(".//div[@name='np_dims']")[0].get("invisible"),
                         "np_cargo_type == 'TiresWheels' or (np_cargo_type == 'Documents' and "
                         "np_sender_point_kind != 'postomat')")
        places = tab.xpath(".//group[@name='np_seats']//list")[0]
        self.assertEqual(places.xpath("field[@name='np_volume']")[0].get("column_invisible"),
                         "parent.np_cargo_type != 'Pallet'")

    def test_blank_float_widget_is_small_and_in_the_bundle(self):
        path = MODULE_DIR / "static" / "src" / "np_float_blank.js"
        self.assertLessEqual(len(path.read_text().splitlines()), 30)
        bundle = self.env["ir.qweb"]._get_asset_bundle("web.assets_backend", js=True, css=False)
        self.assertTrue(any("np_float_blank" in a.url for a in bundle.javascripts))
