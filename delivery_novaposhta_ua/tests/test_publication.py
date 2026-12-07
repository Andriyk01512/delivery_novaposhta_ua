"""Publication release 19.0.1.60.0: the address of the emulator (a third-party service) is set in the
delivery method, the license and the files of the module. The API is mocked."""
import ast
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

from odoo.exceptions import ValidationError
from odoo.tests import tagged

from ..models import np_utils
from .test_api_client import NpClientCase, POST, _resp

GET = "odoo.addons.delivery_novaposhta_ua.models.np_api_client.requests.get"
MODULE_DIR = Path(__file__).resolve().parents[1]


def _pdf():
    r = MagicMock()
    r.status_code = 200
    r.content = b"%PDF-1.4 test"
    return r


@tagged("post_install", "-at_install")
class TestEmulatorAddress(NpClientCase):

    def _url_of_call(self):
        with patch(POST, return_value=_resp({"success": True, "data": []})) as post:
            self.client.call(self.carrier, "Common", "getPackList", {})
        return post.call_args.args[0]

    def test_default_is_the_known_emulator(self):
        self.assertEqual(self.carrier.np_emulator_url, "https://novaposhta.dzyga.ua")
        self.assertEqual(self._url_of_call(), "https://novaposhta.dzyga.ua/v2.0/json/")

    def test_own_emulator_is_used_for_the_api_and_the_label(self):
        self.carrier.np_emulator_url = "https://np-emulator.example.com/"
        self.assertEqual(self._url_of_call(), "https://np-emulator.example.com/v2.0/json/")
        with patch(GET, return_value=_pdf()) as get:
            self.client.download_label(self.carrier, "20450000000001", "pdf_a4")
        self.assertTrue(get.call_args.args[0].startswith("https://np-emulator.example.com/"))

    def test_empty_is_the_default(self):
        self.carrier.np_emulator_url = False
        self.assertEqual(self._url_of_call(), "https://novaposhta.dzyga.ua/v2.0/json/")

    def test_production_ignores_the_emulator_address(self):
        self.carrier.write({"np_emulator_url": "https://np-emulator.example.com", "prod_environment": True})
        self.assertEqual(self._url_of_call(), "https://api.novaposhta.ua/v2.0/json/")

    def test_only_a_plain_https_host(self):
        for bad in ("http://np-emulator.example.com", "https://np-emulator.example.com/v2.0/json/",
                    "https://user:pw@np-emulator.example.com", "https://np-emulator.example.com?x=1",
                    "np-emulator.example.com", "https://", "https://host:port"):
            with self.subTest(bad=bad), self.assertRaises(ValidationError):
                self.carrier.np_emulator_url = bad
        self.carrier.np_emulator_url = "https://np-emulator.example.com:8443"   # a port is allowed

    def test_only_administrators_see_the_field(self):
        self.assertEqual(self.env["delivery.carrier"]._fields["np_emulator_url"].groups, "base.group_system")

    def test_field_help_warns_about_a_third_party_service(self):
        help_text = self.env["delivery.carrier"]._fields["np_emulator_url"].help
        self.assertIn("third-party service", help_text)
        self.assertIn("never real customer data", help_text)


@tagged("post_install", "-at_install")
class TestPublicationFiles(NpClientCase):

    def test_manifest_license_and_author(self):
        manifest = ast.literal_eval((MODULE_DIR / "__manifest__.py").read_text())
        self.assertEqual(manifest["license"], "LGPL-3")
        self.assertEqual(manifest["author"], "Andrii Servetnyk")
        self.assertIn("Not affiliated with Nova Poshta", manifest["description"])
        self.assertEqual(manifest["website"], "https://github.com/Andriyk01512/delivery_novaposhta_ua")

    def test_license_files_in_the_module(self):
        license_text = (MODULE_DIR / "LICENSE").read_text()
        self.assertIn("Copyright (C) 2026 Andrii Servetnyk", license_text)
        self.assertIn("GNU LESSER GENERAL PUBLIC LICENSE", license_text)
        self.assertIn("Version 3", license_text)
        self.assertIn("GNU GENERAL PUBLIC LICENSE", (MODULE_DIR / "COPYING").read_text())

    def test_no_migrations(self):
        self.assertFalse((MODULE_DIR / "migrations").exists())

    def test_old_columns_are_gone(self):
        order_fields = self.env["sale.order"]._fields
        for name in ("np_tires_wheels_id", "np_cargo_amount", "np_street"):
            self.assertNotIn(name, order_fields)
        self.assertNotIn("street", self.env["np.partner.address"]._fields)
        values = [v for v, _l in order_fields["np_cargo_type"].selection]
        self.assertNotIn("Cargo", values)

    def test_manifest_has_no_external_dependencies(self):
        """python-stdnum is a dependency of Odoo itself (package python3-stdnum); the module does not ask for it."""
        manifest = ast.literal_eval((MODULE_DIR / "__manifest__.py").read_text())
        self.assertNotIn("external_dependencies", manifest)

    def test_edrpou_without_stdnum(self):
        self.assertFalse(np_utils.edrpou_check_digit_ok("44440009"))       # wrong check digit
        self.assertEqual(np_utils.normalize_edrpou("44440008"), "44440008")
        with patch.dict(sys.modules, {"stdnum.ua": None}):                 # import fails
            self.assertTrue(np_utils.edrpou_check_digit_ok("44440009"))     # not refused without the library
            self.assertEqual(np_utils.normalize_edrpou("4444 0009"), "44440009")

    def test_icon_is_a_png(self):
        self.assertTrue((MODULE_DIR / "static" / "description" / "icon.png").read_bytes().startswith(b"\x89PNG"))
