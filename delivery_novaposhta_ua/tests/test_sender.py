from unittest.mock import patch

from odoo.exceptions import UserError, ValidationError
from odoo.tests import TransactionCase, tagged

from odoo.addons.delivery_novaposhta_ua.models.np_utils import normalize_phone, phone_for_api

CALL = "odoo.addons.delivery_novaposhta_ua.models.np_api_client.NpApiClient.call"


def _save_answer(cp_ref="cp-1", contact_ref="ct-1"):
    return [{"Ref": cp_ref, "ContactPerson": {"data": [{"Ref": contact_ref}]}}]


@tagged("post_install", "-at_install")
class TestNpSender(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        product = cls.env["product.product"].create({"name": "NP delivery", "type": "service"})
        cls.carrier = cls.env["delivery.carrier"].create({
            "name": "Nova Poshta", "delivery_type": "novaposhta", "product_id": product.id,
            "np_api_key_test": "k",
        })

    def _wizard(self, **kw):
        vals = {"carrier_id": self.carrier.id, "last_name": "Test", "first_name": "Sender",
                "phone": "0501234567"}
        vals.update(kw)
        return self.env["np.sender.wizard"].create(vals)

    def test_phone_normalization(self):
        for raw in ("+380501234567", "380501234567", "0501234567", "+38 (050) 123-45-67", "80501234567"):
            self.assertEqual(normalize_phone(raw), "+380501234567", raw)
        for raw in ("12345", "+48501234567", "", None):
            self.assertIsNone(normalize_phone(raw))
        self.assertEqual(phone_for_api("050 123 45 67"), "380501234567")
        with self.assertRaises(ValidationError):
            phone_for_api("123")

    def test_phone_field_validated_and_normalized(self):
        self.carrier.np_sender_phone = "050-123-45-67"
        self.assertEqual(self.carrier.np_sender_phone, "+380501234567")
        with self.assertRaises(ValidationError):
            self.carrier.np_sender_phone = "abc"

    def test_create_sender_saves_refs(self):
        with patch(CALL, return_value=_save_answer()) as call:
            self._wizard().action_create()
        args = call.call_args[0]
        self.assertEqual(args[1:3], ("Counterparty", "save"))
        props = args[3]
        self.assertEqual(props["Phone"], "380501234567")
        self.assertEqual(props["CounterpartyProperty"], "Sender")
        self.assertEqual(self.carrier.np_sender_ref, "cp-1")
        self.assertEqual(self.carrier.np_sender_contact_ref, "ct-1")
        self.assertEqual(self.carrier.np_sender_phone, "+380501234567")
        self.assertEqual(self.carrier.np_sender_counterparty_id.ref, "cp-1")
        self.assertEqual(self.carrier.np_sender_contact_id.ref, "ct-1")
        # survives reload from the database
        self.carrier.invalidate_recordset()
        self.assertEqual(self.carrier.np_sender_ref, "cp-1")

    def test_second_create_needs_confirmation(self):
        with patch(CALL, return_value=_save_answer()):
            self._wizard().action_create()
        with patch(CALL, return_value=_save_answer("cp-2", "ct-2")) as call:
            with self.assertRaises(UserError):
                self._wizard().action_create()
            call.assert_not_called()
        self.assertEqual(self.carrier.np_sender_ref, "cp-1")
        # explicit confirmation (context set by the button) allows a second sender
        with patch(CALL, return_value=_save_answer("cp-2", "ct-2")):
            self._wizard().with_context(np_force_new_sender=True).action_create()
        self.assertEqual(self.carrier.np_sender_ref, "cp-2")
        self.assertEqual(self.env["np.counterparty"].search_count(
            [("carrier_id", "=", self.carrier.id)]), 2)

    def test_create_sender_bad_answer(self):
        with patch(CALL, return_value=[{"Ref": "cp-1"}]):
            with self.assertRaises(UserError):
                self._wizard().action_create()
        self.assertFalse(self.carrier.np_sender_ref)

    def test_refresh_empty_list_keeps_state(self):
        with patch(CALL, return_value=[]):
            action = self.carrier.action_np_refresh_sender()
        self.assertEqual(action["params"]["type"], "warning")
        self.assertFalse(self.carrier.np_sender_ref)

    def test_refresh_fills_and_selects_single(self):
        def fake(carrier, model, method, props=None):
            if method == "getCounterparties":
                return [{"Ref": "cp-9", "Description": "Sender Co"}]
            return [{"Ref": "ct-9", "Description": "Contact Person"}]
        with patch(CALL, side_effect=fake):
            self.carrier.action_np_refresh_sender()
            self.carrier.action_np_refresh_sender()  # idempotent: no duplicates
        self.assertEqual(self.env["np.counterparty"].search_count(
            [("carrier_id", "=", self.carrier.id)]), 1)
        self.assertEqual(self.carrier.np_sender_ref, "cp-9")
        self.assertEqual(self.carrier.np_sender_contact_ref, "ct-9")
