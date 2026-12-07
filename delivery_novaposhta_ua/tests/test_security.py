from unittest.mock import patch

from odoo.exceptions import AccessError
from odoo.tests import Form, TransactionCase, new_test_user, tagged

from .test_api_client import POST, _resp
from .test_ttn import CALL, NpWaybillCase, _fake_np

SECRET = "super-secret-key-123"


@tagged("post_install", "-at_install")
class TestNpSecurity(NpWaybillCase):
    """Warehouse/sales users work with waybills, but never see API keys."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.carrier.np_api_key_test = SECRET
        cls.carrier.np_api_key_prod = SECRET + "-prod"
        cls.stock_user = new_test_user(cls.env, "np_stock", groups="stock.group_stock_user,base.group_allow_export")
        cls.stock_manager = new_test_user(cls.env, "np_stock_mgr", groups="stock.group_stock_manager,base.group_allow_export")
        cls.sale_user = new_test_user(cls.env, "np_sale", groups="sales_team.group_sale_salesman,base.group_allow_export")
        cls.sale_manager = new_test_user(cls.env, "np_sale_mgr", groups="sales_team.group_sale_manager,base.group_allow_export")

    def test_keys_hidden_from_regular_users(self):
        for user in (self.stock_user, self.stock_manager, self.sale_user, self.sale_manager):
            carrier = self.carrier.with_user(user)
            for fname in ("np_api_key_test", "np_api_key_prod"):
                with self.assertRaises(AccessError, msg="%s read %s" % (user.login, fname)):
                    carrier.read([fname])
                with self.assertRaises(AccessError, msg="%s export %s" % (user.login, fname)):
                    carrier.export_data([fname])
                with self.assertRaises(AccessError, msg="%s search %s" % (user.login, fname)):
                    carrier.search([(fname, "ilike", "secret")])
                self.assertNotIn(fname, carrier.fields_get())
            # a plain read of the whole record must not leak either
            self.assertNotIn(SECRET, str(carrier.read()))
        admin = new_test_user(self.env, "np_admin", groups="base.group_system")
        self.assertEqual(self.carrier.with_user(admin).np_api_key_test, SECRET)

    def test_keys_not_in_form_view(self):
        for user in (self.stock_manager, self.sale_manager):
            arch = self.env["delivery.carrier"].with_user(user).get_view(view_type="form")["arch"]
            self.assertNotIn("np_api_key", arch)
            self.assertNotIn('name="novaposhta"', arch)
        admin = new_test_user(self.env, "np_admin2", groups="base.group_system")
        arch = self.env["delivery.carrier"].with_user(admin).get_view(view_type="form")["arch"]
        self.assertIn("np_api_key_test", arch)

    def test_client_uses_key_for_regular_user(self):
        """The key is read on behalf of the module, so a warehouse user's call works."""
        with patch(POST, return_value=_resp({"success": True, "data": [{}]})) as post:
            self.env["np.api.client"].with_user(self.stock_user).call(
                self.carrier.with_user(self.stock_user), "Common", "getPackList")
        self.assertEqual(post.call_args.kwargs["json"]["apiKey"], SECRET)

    def test_error_text_does_not_leak_key(self):
        with patch(POST, return_value=_resp({"success": False, "errors": ["bad"]})):
            with self.assertRaises(Exception) as cm:
                self.env["np.api.client"].with_user(self.stock_user).call(
                    self.carrier.with_user(self.stock_user), "Common", "getPackList")
        self.assertNotIn(SECRET, str(cm.exception))

    def test_warehouse_user_creates_waybill(self):
        order = self._confirmed_order()
        picking = order.picking_ids.with_user(self.stock_user)
        with patch(CALL, side_effect=_fake_np()):
            self._validate(picking)
        self.assertEqual(picking.state, "done")
        self.assertEqual(picking.np_ttn_number, "20450000000001")
        self.assertEqual(order.np_ttn_number, "20450000000001")

    def test_sender_wizard_admin_only(self):
        for user in (self.stock_manager, self.sale_manager):
            with self.assertRaises(AccessError):
                self.env["np.sender.wizard"].with_user(user).create({
                    "carrier_id": self.carrier.id, "last_name": "A", "first_name": "B", "phone": "0501234567"})

    def test_cache_models_read_only_for_users(self):
        for model in ("np.city", "np.warehouse", "np.counterparty", "np.contact.person"):
            for user in (self.stock_manager, self.sale_manager):
                Model = self.env[model].with_user(user)
                Model.check_access("read")
                with self.assertRaises(AccessError, msg="%s write by %s" % (model, user.login)):
                    Model.check_access("write")

    def test_status_map_editable_by_stock_manager_only(self):
        Map = self.env["np.status.map"]
        Map.with_user(self.stock_manager).create({"code": "999", "np_state": "created"})
        with self.assertRaises(AccessError):
            Map.with_user(self.sale_manager).create({"code": "998", "np_state": "created"})

    def test_status_map_form_selects_state(self):
        """A row can be created choosing the state from the 10 values; the list has a plain selection."""
        Map = self.env["np.status.map"].with_user(self.stock_manager)
        options = [key for key, _label in Map._fields["np_state"]._description_selection(self.env)]
        self.assertEqual(len(options), 10)
        with Form(Map) as form:
            form.code = "997"
            form.description = "test row"
            form.np_state = "at_branch"
            self.assertTrue(form.is_final is False)
            form.np_state = "received"
            self.assertTrue(form.is_final)
        rec = form.record
        self.assertEqual((rec.code, rec.np_state), ("997", "received"))
        arch = self.env.ref("delivery_novaposhta_ua.np_status_map_view_list").arch
        self.assertNotIn('widget="badge"', arch)


@tagged("post_install", "-at_install")
class TestNpMultiCompany(TransactionCase):
    """Two companies, two Nova Poshta methods: separate keys, senders and data."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company_a = cls.env.company
        cls.company_b = cls.env["res.company"].create({"name": "Company B"})

        def make(company, key):
            # In Odoo the carrier's company is the company of its delivery product.
            product = cls.env["product.product"].create(
                {"name": "NP delivery " + key, "type": "service", "company_id": company.id})
            carrier = cls.env["delivery.carrier"].create({
                "name": "NP " + company.name, "delivery_type": "novaposhta",
                "product_id": product.id, "np_api_key_test": key,
            })
            cp = cls.env["np.counterparty"].create({"name": "Sender " + company.name, "ref": "cp-" + key,
                                                    "carrier_id": carrier.id})
            return carrier, cp

        cls.carrier_a, cls.cp_a = make(cls.company_a, "key-a")
        cls.carrier_b, cls.cp_b = make(cls.company_b, "key-b")
        cls.user_a = new_test_user(cls.env, "np_user_a", groups="stock.group_stock_user",
                                   company_id=cls.company_a.id, company_ids=[(6, 0, cls.company_a.ids)])
        cls.user_b = new_test_user(cls.env, "np_user_b", groups="stock.group_stock_user",
                                   company_id=cls.company_b.id, company_ids=[(6, 0, cls.company_b.ids)])

    def test_each_company_sees_own_data(self):
        Carrier = self.env["delivery.carrier"]
        Counterparty = self.env["np.counterparty"]
        self.assertEqual(Carrier.with_user(self.user_a).search([("delivery_type", "=", "novaposhta")]),
                         self.carrier_a)
        self.assertEqual(Carrier.with_user(self.user_b).search([("delivery_type", "=", "novaposhta")]),
                         self.carrier_b)
        self.assertEqual(Counterparty.with_user(self.user_a).search([]), self.cp_a)
        self.assertEqual(Counterparty.with_user(self.user_b).search([]), self.cp_b)
        with self.assertRaises(AccessError):
            self.cp_b.with_user(self.user_a).read(["name"])

    def test_each_carrier_uses_own_key(self):
        client = self.env["np.api.client"]
        for carrier, key in ((self.carrier_a, "key-a"), (self.carrier_b, "key-b")):
            with patch(POST, return_value=_resp({"success": True, "data": [{}]})) as post:
                client.call(carrier, "Common", "getPackList")
            self.assertEqual(post.call_args.kwargs["json"]["apiKey"], key)

    def test_senders_are_independent(self):
        self.carrier_a.write({"np_sender_ref": "snd-a", "np_sender_counterparty_id": self.cp_a.id})
        self.assertFalse(self.carrier_b.np_sender_ref)
        self.assertFalse(self.carrier_b.np_sender_counterparty_id)
        self.assertEqual(self.carrier_a.np_sender_ref, "snd-a")
