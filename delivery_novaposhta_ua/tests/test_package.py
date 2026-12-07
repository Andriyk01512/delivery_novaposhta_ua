from unittest.mock import patch

from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged

CALL = "odoo.addons.delivery_novaposhta_ua.models.np_api_client.NpApiClient.call"
PACKS = [
    {"Ref": "p-1", "Description": "Коробка 1", "Length": "0.4", "Width": "0.3", "Height": "0.2"},
    {"Ref": "p-2", "Description": "Конверт", "Length": "0.35", "Width": "0.25", "Height": "0.02"},
]


@tagged("post_install", "-at_install")
class TestNpPackage(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        product = cls.env["product.product"].create({"name": "NP delivery", "type": "service"})
        cls.carrier = cls.env["delivery.carrier"].create({
            "name": "Nova Poshta", "delivery_type": "novaposhta", "product_id": product.id,
            "np_api_key_test": "k",
        })
        cls.env["ir.config_parameter"].sudo().set_param("product.volume_in_cubic_feet", "0")

    def _packages(self):
        return self.env["stock.package.type"].search([("np_pack_ref", "in", ["p-1", "p-2"])])

    def test_load_converts_meters_to_mm(self):
        with patch(CALL, return_value=PACKS):
            self.carrier.action_np_load_packages()
        box = self._packages().filtered(lambda p: p.np_pack_ref == "p-1")
        self.assertEqual((box.packaging_length, box.width, box.height), (400.0, 300.0, 200.0))
        self.assertEqual(box.package_carrier_type, "novaposhta")
        self.assertFalse(box.base_weight)
        self.assertFalse(box.max_weight)
        self.assertEqual(box.length_uom_name, "mm")

    def test_load_millimeters_kept(self):
        mm = [{"Ref": "p-1", "Description": "Коробка", "Length": "170", "Width": "120", "Height": "98"}]
        with patch(CALL, return_value=mm):
            self.carrier.action_np_load_packages()
        box = self._packages()
        self.assertEqual((box.packaging_length, box.width, box.height), (170.0, 120.0, 98.0))

    def test_load_meters_small(self):
        m = [{"Ref": "p-1", "Description": "Коробка", "Length": "0.2", "Width": "0.15", "Height": "0.1"}]
        with patch(CALL, return_value=m):
            self.carrier.action_np_load_packages()
        box = self._packages()
        self.assertEqual((box.packaging_length, box.width, box.height), (200.0, 150.0, 100.0))

    def test_reload_fixes_inflated_dimensions(self):
        box = self.env["stock.package.type"].create({
            "name": "Коробка", "np_pack_ref": "p-1", "np_prod_environment": False,
            "package_carrier_type": "novaposhta",
            "packaging_length": 170000.0, "width": 120000.0, "height": 98000.0})
        mm = [{"Ref": "p-1", "Description": "Коробка", "Length": "170", "Width": "120", "Height": "98"}]
        with patch(CALL, return_value=mm):
            self.carrier.action_np_load_packages()
        self.assertEqual((box.packaging_length, box.width, box.height), (170.0, 120.0, 98.0))

    def test_safeguard_blocks_unrealistic_box(self):
        vals = {"kind": "warehouse", "city_ref": "c", "weight_kg": 1.0, "volume_m3": 1999200.0,
                "dims_cm": [17000.0, 12000.0, 9800.0], "dims_m": [170.0, 120.0, 98.0],
                "pack_ref": False, "cod": False, "cod_amount": 0.0}
        self.carrier.np_sender_city_id = self.env["np.city"].create({"ref": "s", "name": "S"})
        order = self.env["sale.order"].new({})
        with self.assertRaises(UserError):
            self.carrier._np_price_props(order, vals)

    def test_load_in_feet(self):
        self.env["ir.config_parameter"].sudo().set_param("product.volume_in_cubic_feet", "1")
        with patch(CALL, return_value=PACKS[:1]):
            self.carrier.action_np_load_packages()
        box = self._packages()
        self.assertAlmostEqual(box.packaging_length, 1.3123, places=3)
        self.assertEqual(box.length_uom_name, "ft")

    def test_reload_no_duplicates_keeps_weights(self):
        with patch(CALL, return_value=PACKS):
            self.carrier.action_np_load_packages()
        box = self._packages()[0]
        box.base_weight = 0.5
        changed = [dict(PACKS[0], Length="0.5"), PACKS[1]]
        with patch(CALL, return_value=changed):
            self.carrier.action_np_load_packages()
        self.assertEqual(len(self._packages()), 2)
        box = self._packages().filtered(lambda p: p.np_pack_ref == "p-1")
        self.assertEqual(box.packaging_length, 500.0)
        self.assertEqual(box.base_weight, 0.5)

    def test_loaded_packages_are_not_for_auto_selection_and_reload_keeps_the_mark(self):
        with patch(CALL, return_value=PACKS):
            self.carrier.action_np_load_packages()
        self.assertEqual(self._packages().mapped("np_autopack"), [False, False])
        box = self._packages().filtered(lambda p: p.np_pack_ref == "p-1")
        box.np_autopack = True                  # the owner marks a real box
        changed = [dict(PACKS[0], Description="Коробка 1 нова"), PACKS[1]]
        with patch(CALL, return_value=changed):
            self.carrier.action_np_load_packages()
        self.assertEqual(box.name, "Коробка 1 нова")
        self.assertTrue(box.np_autopack)
        self.assertFalse(self._packages().filtered(lambda p: p.np_pack_ref == "p-2").np_autopack)

    def test_own_box_is_for_auto_selection_by_default(self):
        box = self.env["stock.package.type"].create({"name": "Own", "packaging_length": 100, "width": 100,
                                                     "height": 100})
        self.assertTrue(box.np_autopack)

    def test_package_type_views(self):
        views = self.env["stock.package.type"].get_views([(False, "list"), (False, "form"), (False, "search")])
        self.assertIn('name="np_autopack"', views["views"]["list"]["arch"])
        self.assertIn("boolean_toggle", views["views"]["list"]["arch"])
        self.assertIn('name="np_autopack"', views["views"]["form"]["arch"])
        self.assertIn('filter name="np_autopack"', views["views"]["search"]["arch"])

    def test_manual_box(self):
        box = self.env["stock.package.type"].create(
            {"name": "My box", "packaging_length": 300, "width": 200, "height": 100,
             "max_weight": 10, "base_weight": 0.2})
        self.assertEqual(box.package_carrier_type, "none")
        # the delivery method has no default box any more (19.0.1.29.0): the packing chooses it
        self.assertNotIn("np_default_package_id", self.carrier._fields)

    def test_cm_conversion(self):
        from odoo.addons.delivery_novaposhta_ua.models import np_utils
        self.assertEqual(np_utils.odoo_length_to_cm(self.env, 400.0), 40.0)
