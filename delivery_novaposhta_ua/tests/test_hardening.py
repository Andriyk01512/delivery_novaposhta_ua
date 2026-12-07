"""Hardening of 19.0.1.59.0 (hardening audit): the status cron goes on after one broken
waybill, parallel directory searches, the rate limit of NP, two companies, the settings buttons, the API key
in the label URL, the uninstall of the provider."""
import logging
from datetime import timedelta
from unittest.mock import patch

import psycopg2

from odoo import fields
from odoo.exceptions import AccessError, UserError
from odoo.tests import TransactionCase, new_test_user, tagged

from ..models import np_api_client, np_directory
from ..models.np_api_client import NpApiError
from .common import NpOrderCase
from .test_status import NpStatusCase
from .test_ttn import CALL, _fake_np

PICKING = "odoo.addons.delivery_novaposhta_ua.models.stock_picking.StockPicking"


@tagged("post_install", "-at_install")
class TestStatusCronIsolation(NpStatusCase):
    """One waybill whose answer cannot be stored does not stop the others nor hold the queue."""

    def setUp(self):
        super().setUp()
        self.second = self._confirmed_order().picking_ids
        with patch(CALL, side_effect=_fake_np()):
            self._validate(self.second)
        # two different numbers (the fake NP gives the same one to every waybill)
        self.second.np_ttn_number = "20450000000002"

    def _answer(self, carrier, model, method, props=None):
        return [{"Number": d["DocumentNumber"], "StatusCode": "901", "Status": "У дорозі"}
                for d in props["Documents"]]

    def _apply_breaking_on(self, broken):
        original = type(self.picking)._np_apply_status_row

        def apply(picking, row):
            if picking == broken:
                raise KeyError("unexpected answer")
            return original(picking, row)
        return patch("%s._np_apply_status_row" % PICKING, autospec=True, side_effect=apply)

    def test_one_broken_waybill_does_not_stop_the_others(self):
        with patch(CALL, side_effect=self._answer), self._apply_breaking_on(self.picking), \
                self.assertLogs("odoo.addons.delivery_novaposhta_ua.models.stock_picking", "WARNING") as logs:
            changed = self.env["stock.picking"]._np_update_status()
        self.assertEqual(changed, 1)
        self.assertEqual(self.second.np_state, "in_transit")
        self.assertFalse(self.second.np_status_error)
        self.assertEqual(self.picking.np_state, "created")   # its savepoint is rolled back
        self.assertIn("Status update failed: KeyError", self.picking.np_status_error)
        self.assertTrue(any("was not stored" in line for line in logs.output))

    def test_broken_waybill_goes_to_the_end_of_the_queue(self):
        with patch(CALL, side_effect=self._answer), self._apply_breaking_on(self.picking):
            self.env["stock.picking"]._np_update_status()
        self.assertTrue(self.picking.np_status_attempt)
        # the waybill tried last time comes after a waybill never tried
        self.second.np_status_attempt = False
        order = self.env["stock.picking"].search(
            self.picking._np_tracking_domain(),
            order="np_status_attempt asc nulls first, np_status_date asc, id asc")
        self.assertEqual(order[0], self.second)
        # an older try goes first: the queue moves on, never the same waybill first every time
        self.second.np_status_attempt = fields.Datetime.now()
        self.picking.np_status_attempt = fields.Datetime.now() - timedelta(hours=1)
        with patch.object(type(self.env["stock.picking"]), "_np_update_status_batch", autospec=True,
                          return_value=0) as batch, \
                patch("odoo.addons.delivery_novaposhta_ua.models.np_constants.TRACKING_BATCH", 1):
            self.env["stock.picking"]._np_update_status()
        self.assertEqual(batch.call_args_list[0].args[0], self.picking)

    def test_the_error_is_cleared_by_a_good_answer(self):
        with patch(CALL, side_effect=self._answer), self._apply_breaking_on(self.picking):
            self.env["stock.picking"]._np_update_status()
        self.assertTrue(self.picking.np_status_error)
        with patch(CALL, side_effect=self._answer):
            self.env["stock.picking"]._np_update_status()
        self.assertFalse(self.picking.np_status_error)
        self.assertEqual(self.picking.np_state, "in_transit")

    def test_failed_request_is_written_on_the_waybills(self):
        with patch(CALL, side_effect=UserError("Nova Poshta did not answer in time.")), \
                self.assertLogs("odoo.addons.delivery_novaposhta_ua.models.stock_picking", "WARNING"):
            self.env["stock.picking"]._np_update_status()
        self.assertIn("did not answer in time", self.picking.np_status_error)
        self.assertTrue(self.picking.np_status_attempt)


@tagged("post_install", "-at_install")
class TestDirectoryRace(TransactionCase):
    """Two searches at once store the same branch: the second one is not an error."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.city = cls.env["np.city"].create({"name": "Львів", "ref": "city-r"})

    def test_parallel_create_of_the_same_ref(self):
        Warehouse = self.env["np.warehouse"]
        vals = {"ref": "wh-r", "name": "Відділення №1", "city_id": self.city.id, "prod_environment": False}
        first = Warehouse._np_create_cached(dict(vals))
        self.assertTrue(first)
        # the other request stored it first: unique(ref, prod_environment) refuses, no error, no row
        with self.assertLogs("odoo.addons.delivery_novaposhta_ua.models.np_directory", "INFO"):
            second = Warehouse._np_create_cached(dict(vals))
        self.assertFalse(second)
        self.assertEqual(Warehouse.search_count([("ref", "=", "wh-r")]), 1)
        # the transaction is still usable
        self.assertEqual(Warehouse.search([("ref", "=", "wh-r")]), first)

    def test_upsert_skips_a_row_stored_by_another_request(self):
        """Between the search of the existing rows and the create, a parallel request stored a row."""
        City = self.env["np.city"]
        original = type(City)._np_create_cached

        def parallel(model, vals):
            if vals["ref"] == "c-2":
                with self.env.cr.savepoint():
                    model.sudo().create(dict(vals))   # what the parallel request stored first
            return original(model, vals)
        items = [{"Ref": "c-1", "Description": "Броди"}, {"Ref": "c-2", "Description": "Броди-2"}]
        carrier = self.env["delivery.carrier"].new({"delivery_type": "novaposhta", "prod_environment": False})
        with patch.object(type(City), "_np_create_cached", autospec=True, side_effect=parallel), \
                self.assertLogs("odoo.addons.delivery_novaposhta_ua.models.np_directory", "INFO"):
            found = City._np_upsert(carrier, items)
        self.assertEqual(found.mapped("ref"), ["c-1"])
        self.assertEqual(City.search_count([("ref", "in", ("c-1", "c-2"))]), 2)

    def test_unique_violation_is_the_one_caught(self):
        self.assertTrue(issubclass(psycopg2.errors.UniqueViolation, psycopg2.IntegrityError))


@tagged("post_install", "-at_install")
class TestWarehouseSearchLimits(NpOrderCase):
    """Branch search: from 2 characters, a fresh request is not repeated, 'To many requests' pauses the live
    search."""

    def setUp(self):
        super().setUp()
        np_directory._paused_until.clear()
        self.addCleanup(np_directory._paused_until.clear)
        self.env.registry.__dict__["_np_types_failed"] = {False: fields.Datetime.now()}
        self.wh = self.env["np.warehouse"].with_context(np_carrier_id=self.carrier.id, np_city_id=self.city.id)

    def test_one_character_searches_the_cache_only(self):
        with patch(CALL, return_value=[]) as call:
            self.wh.name_search("1")
        call.assert_not_called()

    def test_fresh_request_is_not_asked_again(self):
        """19.0.1.60.0: the freshness is of the request (city + text), not of cached rows that match: the
        cache may hold only the first page of another text."""
        items = [{"Ref": "w-f1", "Description": "Відділення №71"}]
        with patch(CALL, return_value=items) as call:
            self.wh.name_search("Відділення")
            res = self.wh.name_search("Відділення")
        self.assertEqual(call.call_count, 1)
        self.assertIn("Відділення №71", [n for _i, n in res])
        with patch(CALL, return_value=items) as call:
            self.wh.name_search("Відділення №7")   # a number not in the cache: NP is asked
        # WarehouseId, then (no №7 in the answer) the number as a text
        self.assertEqual(call.call_count, 2)
        # an old request is asked again
        self.env["np.directory.query"].sudo().search([]).fetched_date = fields.Datetime.now() - timedelta(days=2)
        with patch(CALL, return_value=items) as call:
            self.wh.name_search("Відділення")
        self.assertEqual(call.call_count, 1)

    def test_too_many_requests_pauses_and_tells_the_user(self):
        error = NpApiError("Nova Poshta error (Address.getWarehouses): To many requests", np_text="To many requests")
        with patch(CALL, side_effect=error) as call, \
                patch.object(type(self.env.user), "_bus_send", autospec=True) as bus:
            res = self.wh.name_search("№9")
            self.wh.name_search("№8")   # paused: NP is not asked
        self.assertEqual(res, [])
        self.assertEqual(call.call_count, 1)
        self.assertEqual(bus.call_args.args[1], "simple_notification")
        self.assertIn("too many requests", bus.call_args.args[2]["message"])
        self.assertEqual(bus.call_args.args[2]["type"], "warning")
        # after the pause NP is asked again
        np_directory._paused_until.clear()
        with patch(CALL, return_value=[]) as call:
            self.wh.name_search("№8")
        self.assertEqual(call.call_count, 2)   # WarehouseId, then the number as a text (nothing came)


@tagged("post_install", "-at_install")
class TestHardeningMultiCompany(TransactionCase):
    """Two companies: the live search never takes the method (key) of the other company; the address book of a
    customer follows the company of the customer."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company_a = cls.env.company
        cls.company_b = cls.env["res.company"].create({"name": "Company B (hardening)"})

        def make(company, key):
            product = cls.env["product.product"].create(
                {"name": "NP delivery " + key, "type": "service", "company_id": company.id})
            return cls.env["delivery.carrier"].create({
                "name": "NP " + company.name, "delivery_type": "novaposhta",
                "product_id": product.id, "np_api_key_test": key})

        cls.carrier_a = make(cls.company_a, "key-ha")
        cls.carrier_b = make(cls.company_b, "key-hb")
        groups = "stock.group_stock_user,sales_team.group_sale_salesman"
        cls.user_a = new_test_user(cls.env, "np_h_user_a", groups=groups,
                                   company_id=cls.company_a.id, company_ids=[(6, 0, cls.company_a.ids)])
        cls.user_b = new_test_user(cls.env, "np_h_user_b", groups=groups,
                                   company_id=cls.company_b.id, company_ids=[(6, 0, cls.company_b.ids)])
        cls.partner_a = cls.env["res.partner"].create({"name": "Customer A", "company_id": cls.company_a.id})
        cls.partner_b = cls.env["res.partner"].create({"name": "Customer B", "company_id": cls.company_b.id})
        cls.partner_shared = cls.env["res.partner"].create({"name": "Customer shared", "company_id": False})
        city = cls.env["np.city"].create({"name": "Київ", "ref": "city-h"})
        branch = cls.env["np.warehouse"].create({"name": "Відділення №1", "ref": "wh-h", "city_id": city.id})
        for partner in (cls.partner_a, cls.partner_b, cls.partner_shared):
            cls.env["np.partner.contact"].create({
                "partner_id": partner.id, "last_name": partner.name, "first_name": "Ім'я", "phone": "0670000001"})
            cls.env["np.partner.address"].create({"partner_id": partner.id, "city_id": city.id, "kind": "warehouse",
                                                  "warehouse_id": branch.id})

    def test_search_without_carrier_takes_the_own_company(self):
        for user, carrier in ((self.user_a, self.carrier_a), (self.user_b, self.carrier_b)):
            found = self.env["np.city"].with_user(user)._np_context_carrier()
            self.assertEqual(found, carrier, user.login)

    def test_search_without_own_carrier_takes_none(self):
        self.carrier_b.active = False
        with self.assertLogs("odoo.addons.delivery_novaposhta_ua.models.np_directory", "WARNING"):
            self.assertIsNone(self.env["np.city"].with_user(self.user_b)._np_context_carrier())

    def test_key_of_the_other_company_is_never_used(self):
        self.carrier_b.active = False
        with patch(CALL) as call:
            self.env["np.city"].with_user(self.user_b).name_search("Київ")
        call.assert_not_called()

    def test_address_book_follows_the_company_of_the_customer(self):
        for model in ("np.partner.contact", "np.partner.address"):
            rows_a = self.env[model].with_user(self.user_a).search([])
            rows_b = self.env[model].with_user(self.user_b).search([])
            self.assertIn(self.partner_a, rows_a.partner_id, model)
            self.assertNotIn(self.partner_b, rows_a.partner_id, model)
            self.assertIn(self.partner_b, rows_b.partner_id, model)
            self.assertNotIn(self.partner_a, rows_b.partner_id, model)
            # a customer without a company is shared
            self.assertIn(self.partner_shared, rows_a.partner_id, model)
            self.assertIn(self.partner_shared, rows_b.partner_id, model)
            other = self.env[model].search([("partner_id", "=", self.partner_b.id)])
            with self.assertRaises(AccessError):
                other.with_user(self.user_a).read(["partner_id"])


@tagged("post_install", "-at_install")
class TestSettingsButtonsAccess(TransactionCase):
    """The buttons of the tab 'Nova Poshta settings' are for administrators only, also by RPC."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        product = cls.env["product.product"].create({"name": "NP delivery btn", "type": "service"})
        cls.carrier = cls.env["delivery.carrier"].create({
            "name": "NP buttons", "delivery_type": "novaposhta", "product_id": product.id,
            "np_api_key_test": "key-btn"})
        cls.sale_manager = new_test_user(cls.env, "np_h_sale_mgr", groups="sales_team.group_sale_manager")
        cls.stock_manager = new_test_user(cls.env, "np_h_stock_mgr", groups="stock.group_stock_manager")

    def test_other_users_are_refused(self):
        for user in (self.sale_manager, self.stock_manager):
            carrier = self.carrier.with_user(user)
            for action in ("action_np_test_connection", "action_np_refresh_sender", "action_np_load_packages",
                           "action_np_load_tires_wheels", "action_np_load_warehouse_types",
                           "action_np_create_sender"):
                with patch(CALL) as call, self.assertRaises(AccessError, msg="%s %s" % (user.login, action)):
                    getattr(carrier, action)()
                call.assert_not_called()

    def test_administrator_may(self):
        with patch(CALL, return_value=[]):
            self.assertEqual(self.carrier.action_np_test_connection()["tag"], "display_notification")


@tagged("post_install", "-at_install")
class TestLabelKeyInLogs(TransactionCase):
    """The label URL holds the key: the HTTP libraries' log records never show it, at any level."""

    def test_urllib3_debug_line_is_scrubbed(self):
        logger = logging.getLogger("urllib3.connectionpool")
        with self.assertLogs(logger, "DEBUG") as logs:
            old = logger.level
            logger.setLevel(logging.DEBUG)
            try:
                logger.debug('%s://%s:%s "%s %s %s" %s %s', "https", "my.novaposhta.ua", 443, "GET",
                             "/orders/printMarking100x100/orders[]/20450000000001/type/pdf/apiKey/SECRETKEY42",
                             "HTTP/1.1", 200, 1234)
            finally:
                logger.setLevel(old)
        self.assertNotIn("SECRETKEY42", logs.output[0])
        self.assertIn("apiKey/***", logs.output[0])

    def test_filter_on_every_library_logger(self):
        for name in np_api_client.SCRUBBED_LOGGERS:
            filters = logging.getLogger(name).filters
            self.assertEqual(sum(isinstance(f, np_api_client._ScrubApiKeyFilter) for f in filters), 1, name)
        np_api_client._install_log_scrubber()   # a second install adds nothing
        self.assertEqual(sum(isinstance(f, np_api_client._ScrubApiKeyFilter)
                             for f in logging.getLogger("urllib3.connectionpool").filters), 1)


@tagged("post_install", "-at_install")
class TestUninstallProvider(TransactionCase):
    """Uninstall: the Nova Poshta methods become a fixed price of 0 and are archived."""

    def test_ondelete_archives(self):
        product = self.env["product.product"].create({"name": "NP delivery un", "type": "service"})
        carrier = self.env["delivery.carrier"].create({
            "name": "NP uninstall", "delivery_type": "novaposhta", "product_id": product.id, "fixed_price": 9})
        ondelete = self.env["delivery.carrier"]._fields["delivery_type"].ondelete["novaposhta"]
        ondelete(carrier)
        self.assertEqual((carrier.delivery_type, carrier.fixed_price, carrier.active), ("fixed", 0.0, False))
