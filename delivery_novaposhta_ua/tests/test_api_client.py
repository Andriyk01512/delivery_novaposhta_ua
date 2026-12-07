import os
from unittest.mock import MagicMock, patch

import requests

from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged

POST = "odoo.addons.delivery_novaposhta_ua.models.np_api_client.requests.post"


def _resp(json_data=None, status=200, bad_json=False):
    r = MagicMock()
    r.status_code = status
    r.history = []   # no redirect (a MagicMock attribute would be truthy)
    if bad_json:
        r.json.side_effect = ValueError("no json")
    else:
        r.json.return_value = json_data
    return r


class NpClientCase(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        product = cls.env["product.product"].create({"name": "NP delivery", "type": "service"})
        cls.carrier = cls.env["delivery.carrier"].create({
            "name": "Nova Poshta", "delivery_type": "novaposhta", "product_id": product.id,
            "np_api_key_test": "test-key-1", "np_api_key_prod": "prod-key-1",
        })
        cls.client = cls.env["np.api.client"]


@tagged("post_install", "-at_install")
class TestNpClientMocked(NpClientCase):
    def test_redirect_to_cached_file_with_plain_list(self):
        resp = _resp([{"Ref": "w1"}])
        resp.history = [MagicMock(status_code=303)]
        with patch(POST, return_value=resp):
            self.assertEqual(self.client.call(self.carrier, "Address", "getWarehouses", {}), [{"Ref": "w1"}])

    def test_redirect_to_cached_file_with_data_only(self):
        resp = _resp({"data": [{"Ref": "w1"}]})
        resp.history = [MagicMock(status_code=303)]
        with patch(POST, return_value=resp):
            self.assertEqual(self.client.call(self.carrier, "Address", "getWarehouses", {}), [{"Ref": "w1"}])

    def test_plain_list_without_redirect_is_still_an_error(self):
        resp = _resp([{"Ref": "w1"}])
        resp.history = []
        with patch(POST, return_value=resp), self.assertRaises(UserError):
            self.client.call(self.carrier, "Address", "getWarehouses", {})

    def test_redirect_with_error_answer_is_still_an_error(self):
        resp = _resp({"success": False, "errors": ["bad"]})
        resp.history = [MagicMock(status_code=303)]
        with patch(POST, return_value=resp), self.assertRaises(UserError):
            self.client.call(self.carrier, "Address", "getWarehouses", {})

    def test_success_returns_data_and_builds_payload(self):
        with patch(POST, return_value=_resp({"success": True, "data": [{"a": 1}]})) as post:
            data = self.client.call(self.carrier, "Common", "getPackList", {"x": 1})
        self.assertEqual(data, [{"a": 1}])
        args, kwargs = post.call_args
        self.assertIn("dzyga", args[0])
        self.assertEqual(kwargs["json"], {
            "apiKey": "test-key-1", "modelName": "Common",
            "calledMethod": "getPackList", "methodProperties": {"x": 1},
        })
        self.assertTrue(kwargs["timeout"])

    def test_prod_mode_uses_prod_url_and_key(self):
        self.carrier.prod_environment = True
        with patch(POST, return_value=_resp({"success": True, "data": []})) as post:
            self.client.call(self.carrier, "Common", "getPackList")
        args, kwargs = post.call_args
        self.assertIn("api.novaposhta.ua", args[0])
        self.assertEqual(kwargs["json"]["apiKey"], "prod-key-1")

    def test_missing_key(self):
        self.carrier.np_api_key_test = False
        with patch(POST) as post, self.assertRaises(UserError):
            self.client.call(self.carrier, "Common", "getPackList")
        post.assert_not_called()

    def test_np_error(self):
        resp = _resp({"success": False, "errors": ["API key expired"], "data": []})
        with patch(POST, return_value=resp), self.assertRaises(UserError) as cm:
            self.client.call(self.carrier, "Common", "getPackList")
        self.assertIn("API key expired", str(cm.exception))

    def test_network_problems_become_user_error(self):
        for exc in (requests.Timeout(), requests.ConnectionError("boom")):
            with patch(POST, side_effect=exc), self.assertRaises(UserError):
                self.client.call(self.carrier, "Common", "getPackList")

    def test_bad_http_and_bad_json(self):
        with patch(POST, return_value=_resp(status=502)), self.assertRaises(UserError):
            self.client.call(self.carrier, "Common", "getPackList")
        with patch(POST, return_value=_resp(bad_json=True)), self.assertRaises(UserError):
            self.client.call(self.carrier, "Common", "getPackList")
        with patch(POST, return_value=_resp(["not a dict"])), self.assertRaises(UserError):
            self.client.call(self.carrier, "Common", "getPackList")

    def test_key_not_logged(self):
        resp = _resp({"success": False, "errors": ["bad"]})
        with self.assertLogs("odoo.addons.delivery_novaposhta_ua", level="DEBUG") as logs:
            with patch(POST, return_value=resp), self.assertRaises(UserError):
                self.client.call(self.carrier, "Common", "getPackList")
        self.assertNotIn("test-key-1", "\n".join(logs.output))

    def test_test_connection_button(self):
        with patch(POST, return_value=_resp({"success": True, "data": [{}, {}]})):
            action = self.carrier.action_np_test_connection()
        self.assertEqual(action["tag"], "display_notification")
        self.assertEqual(action["params"]["type"], "success")


@tagged("post_install", "-at_install", "np_emulator")
class TestNpClientEmulator(NpClientCase):
    """Runs only when NP_API_KEY_TEST is set in the environment of the Odoo process."""

    def test_pack_list(self):
        key = os.environ.get("NP_API_KEY_TEST")
        if not key:
            self.skipTest("NP_API_KEY_TEST is not set")
        self.carrier.np_api_key_test = key
        packs = self.client.call(self.carrier, "Common", "getPackList")
        self.assertTrue(packs)
