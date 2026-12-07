import json
from datetime import date, timedelta
from unittest.mock import patch

import requests

from odoo import fields
from odoo.exceptions import UserError
from odoo.tests import tagged

from .common import NpOrderCase

CALL = "odoo.addons.delivery_novaposhta_ua.models.np_api_client.NpApiClient.call"


def _fake_np(fail_save=False):
    """side_effect for np.api.client.call that answers like the emulator (probe-results)."""
    def fake(carrier, model, method, props=None):
        if (model, method) == ("Counterparty", "save"):
            return [{"Ref": "rcp-1", "ContactPerson": {"data": [{"Ref": "rcp-contact-1"}]}}]
        if (model, method) == ("Address", "save"):
            return [{"Ref": "addr-1", "Description": "вул. Шевченка, 1"}]
        if (model, method) == ("InternetDocument", "save"):
            if fail_save:
                raise UserError("Nova Poshta error (InternetDocument.save): Recipient is invalid")
            return [{"Ref": "doc-1", "IntDocNumber": "20450000000001",
                     "CostOnSite": 75.2, "EstimatedDeliveryDate": "21.11.2026"}]
        raise AssertionError("unexpected call %s.%s" % (model, method))
    return fake


class NpWaybillCase(NpOrderCase):
    """Carrier with a sender and helpers to confirm and validate an order."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.sender_city = cls.env["np.city"].create({"ref": "city-s", "name": "Київ"})
        cls.sender_branch = cls.env["np.warehouse"].create(
            {"ref": "wh-s", "name": "Відділення №5", "city_id": cls.sender_city.id})
        cls.carrier.write({
            "np_sender_ref": "snd-1", "np_sender_contact_ref": "snd-contact-1",
            "np_sender_phone": "0501112233", "np_sender_city_id": cls.sender_city.id,
            "np_sender_warehouse_id": cls.sender_branch.id,
        })

    def _confirmed_order(self, carrier=None, cod=False):
        order = self._order()
        carrier = carrier or self.carrier
        order.carrier_id = carrier
        if carrier == self.carrier:
            order.write({
                "np_delivery_kind": "warehouse", "np_city_id": self.city.id,
                "np_warehouse_id": self.branch.id, "np_recipient_last_name": "Шевченко",
                "np_recipient_first_name": "Тарас", "np_recipient_phone": "0671234567",
                "np_total_weight": 4.6, "np_cod": cod, "np_cod_amount": 700.0,
            })
        order.action_confirm()
        return order

    def _validate(self, picking):
        for move in picking.move_ids:
            move.quantity = move.product_uom_qty
        picking.move_ids.picked = True
        return picking.button_validate()


@tagged("post_install", "-at_install")
class TestNpWaybill(NpWaybillCase):
    """Waybill (TTN) creation on delivery validation. The API is mocked."""

    def test_waybill_created(self):
        order = self._confirmed_order(cod=True)
        picking = order.picking_ids
        self.assertEqual(picking.carrier_id, self.carrier)
        with patch(CALL, side_effect=_fake_np()) as call:
            self._validate(picking)
        self.assertEqual(picking.state, "done")
        self.assertEqual(picking.np_ttn_number, "20450000000001")
        self.assertEqual(picking.carrier_tracking_ref, "20450000000001")
        self.assertEqual(picking.np_ttn_ref, "doc-1")
        self.assertEqual(picking.np_state, "created")
        self.assertEqual(picking.np_cost_on_site, 75.2)
        self.assertEqual(picking.np_estimated_date, date(2026, 11, 21))
        self.assertTrue(picking.np_status_date)
        self.assertEqual(order.np_ttn_number, "20450000000001")
        self.assertEqual(order.np_state, "created")
        self.assertEqual(order.np_estimated_date, date(2026, 11, 21))
        self.assertTrue(any("20450000000001" in (m.body or "") for m in picking.message_ids))
        methods = [c.args[1:3] for c in call.call_args_list]
        self.assertEqual(methods, [("Counterparty", "save"), ("InternetDocument", "save")])
        recipient = call.call_args_list[0].args[3]
        self.assertEqual(recipient["CounterpartyProperty"], "Recipient")
        self.assertEqual(recipient["Phone"], "380671234567")
        props = call.call_args_list[1].args[3]
        self.assertEqual(props["Sender"], "snd-1")
        self.assertEqual(props["ContactSender"], "snd-contact-1")
        self.assertEqual(props["SenderAddress"], "wh-s")
        self.assertEqual(props["CitySender"], "city-s")
        self.assertEqual(props["Recipient"], "rcp-1")
        self.assertEqual(props["ContactRecipient"], "rcp-contact-1")
        self.assertEqual(props["RecipientAddress"], "wh-1")
        self.assertEqual(props["CityRecipient"], "city-1")
        self.assertEqual(props["ServiceType"], "WarehouseWarehouse")
        self.assertEqual(props["Weight"], "4.600")
        self.assertRegex(props["DateTime"], r"^\d\d\.\d\d\.\d{4}$")
        self.assertNotIn("RedeliveryCalculate", props)
        self.assertEqual(props["BackwardDeliveryData"][0]["RedeliveryString"], "700")

    def _sent_props(self, **order_vals):
        order = self._confirmed_order()
        order.write(order_vals)
        with patch(CALL, side_effect=_fake_np()) as call:
            self._validate(order.picking_ids)
        return call.call_args_list[1].args[3]

    def test_waybill_weight_is_goods_plus_box_of_the_order(self):
        """The weight of save/update is the total weight of the order (goods 0.30 + box 0.05), for the
        waybill and its place; without the box in the order (a waybill made before it) it is the goods only."""
        order = self._confirmed_order()
        order.write({"np_goods_weight": 0.3, "np_box_weight": 0.05, "np_total_weight": 0.35})
        props = self.carrier._np_price_props(order, order._np_rate_values())
        self.assertEqual((props["Weight"], props["OptionsSeat"][0]["weight"]), ("0.350", "0.350"))
        order.write({"np_box_weight": 0.0, "np_total_weight": 0.3})
        props = self.carrier._np_price_props(order, order._np_rate_values())
        self.assertEqual((props["Weight"], props["OptionsSeat"][0]["weight"]), ("0.300", "0.300"))

    def test_waybill_block_from_order(self):
        today = fields.Date.context_today(self.env.user)
        day = today + timedelta(days=2)
        props = self._sent_props(np_doc_description="Gift box", np_doc_payment_method="NonCash",
                                 np_doc_send_date=day)
        self.assertEqual(props["Description"], "Gift box")
        self.assertEqual(props["PaymentMethod"], "NonCash")
        self.assertEqual(props["DateTime"], day.strftime("%d.%m.%Y"))

    def test_waybill_block_defaults(self):
        props = self._sent_props()
        self.assertEqual(props["PaymentMethod"], self.carrier.np_payment_method)
        self.assertEqual(props["DateTime"], fields.Date.context_today(self.env.user).strftime("%d.%m.%Y"))
        self.assertTrue(props["Description"])

    def test_waybill_past_send_date_is_today(self):
        today = fields.Date.context_today(self.env.user)
        props = self._sent_props(np_doc_send_date=today - timedelta(days=3))
        self.assertEqual(props["DateTime"], today.strftime("%d.%m.%Y"))

    def test_payload_snapshot_saved(self):
        """What was sent to NP is stored (JSON, no API key): editing starts from it."""
        picking = self._confirmed_order(cod=True).picking_ids
        with patch(CALL, side_effect=_fake_np()) as call:
            self._validate(picking)
        sent = call.call_args_list[1].args[3]
        self.assertEqual(json.loads(picking.np_doc_payload), sent)
        self.assertNotIn("apiKey", picking.np_doc_payload)
        self.assertNotIn("\"k\"", picking.np_doc_payload)   # the test key

    def test_snapshot_cleared_on_cancel(self):
        picking = self._confirmed_order().picking_ids
        with patch(CALL, side_effect=_fake_np()):
            self._validate(picking)
        self.assertTrue(picking.np_doc_payload)
        with patch(CALL, side_effect=_fake_cancel()):
            picking.cancel_shipment()
        self.assertFalse(picking.np_doc_payload)

    def test_cost_breakdown_with_cod(self):
        """Transfer shows NP delivery + COD fee (from the order calculation) = NP total."""
        order = self._confirmed_order(cod=True)
        order.np_cod_fee = 25.0
        picking = order.picking_ids
        with patch(CALL, side_effect=_fake_np()):
            self._validate(picking)
        self.assertEqual(picking.np_cost_on_site, 75.2)
        self.assertEqual(picking.np_cod_fee, 25.0)
        self.assertAlmostEqual(picking.np_cost_total, 100.2)

    def test_cost_breakdown_without_cod(self):
        """Without COD the fee is zero even if the order still remembers an old one."""
        order = self._confirmed_order(cod=False)
        order.np_cod_fee = 25.0
        picking = order.picking_ids
        with patch(CALL, side_effect=_fake_np()):
            self._validate(picking)
        self.assertEqual(picking.np_cod_fee, 0.0)
        self.assertAlmostEqual(picking.np_cost_total, 75.2)

    def test_np_error_keeps_picking_not_done(self):
        """Odoo rolls the whole validation back: the picking stays ready, no TTN data."""
        picking = self._confirmed_order().picking_ids
        with patch(CALL, side_effect=_fake_np(fail_save=True)):
            with self.assertRaises(UserError):
                self._validate(picking)
        self.env.invalidate_all()
        self.assertNotEqual(picking.state, "done")
        self.assertFalse(picking.np_ttn_number)
        self.assertFalse(picking.carrier_tracking_ref)

    def test_no_second_waybill(self):
        picking = self._confirmed_order().picking_ids
        with patch(CALL, side_effect=_fake_np()):
            self._validate(picking)
        with patch(CALL, side_effect=_fake_np()) as call:
            picking._send_confirmation_email()   # core skips: tracking ref exists
            picking.carrier_tracking_ref = False
            picking.send_to_shipper()           # our own guard: TTN already stored
        call.assert_not_called()
        self.assertEqual(picking.carrier_tracking_ref, "20450000000001")

    def test_print_label_off_no_waybill(self):
        picking = self._confirmed_order().picking_ids
        picking.picking_type_id.print_label = False
        with patch(CALL, side_effect=_fake_np()) as call:
            self._validate(picking)
        call.assert_not_called()
        self.assertEqual(picking.state, "done")
        self.assertFalse(picking.np_ttn_number)

    def test_other_carrier_untouched(self):
        picking = self._confirmed_order(carrier=self.fixed_carrier).picking_ids
        with patch(CALL, side_effect=_fake_np()) as call:
            self._validate(picking)
        call.assert_not_called()
        self.assertEqual(picking.state, "done")
        self.assertFalse(picking.np_ttn_number)

    def test_missing_order_data(self):
        picking = self._confirmed_order().picking_ids
        picking.sale_id.np_recipient_phone = False
        with patch(CALL, side_effect=_fake_np()) as call:
            with self.assertRaises(UserError):
                self.carrier.send_shipping(picking)
        call.assert_not_called()


GET = "odoo.addons.delivery_novaposhta_ua.models.np_api_client.requests.get"
SECRET = "SECRETKEY0123456789"
LOGGER = "odoo.addons.delivery_novaposhta_ua.models.np_api_client"


class _Resp:
    def __init__(self, content, status=200):
        self.content, self.status_code = content, status


@tagged("post_install", "-at_install")
class TestNpLabel(NpWaybillCase):
    """Label download: the API key (part of the URL) never leaks."""

    def setUp(self):
        super().setUp()
        self.carrier.np_api_key_test = SECRET
        self.picking = self._confirmed_order().picking_ids
        with patch(CALL, side_effect=_fake_np()):
            self._validate(self.picking)

    def _assert_no_key(self, *texts):
        for text in texts:
            self.assertNotIn(SECRET, str(text))

    def test_label_attached(self):
        with patch(GET, return_value=_Resp(b"%PDF-1.4 label")) as get, self.assertLogs(LOGGER, "INFO") as logs:
            action = self.picking.action_np_print_label()
        url = get.call_args.args[0]
        self.assertIn("20450000000001", url)
        self.assertIn("printMarking100x100", url)
        attachment = self.env["ir.attachment"].search(
            [("res_model", "=", "stock.picking"), ("res_id", "=", self.picking.id),
             ("name", "like", "LabelShipping-novaposhta")])
        self.assertEqual(len(attachment), 1)
        self.assertEqual(attachment.raw, b"%PDF-1.4 label")
        self.assertIn(str(attachment.id), action["url"])
        self._assert_no_key(attachment.name, action["url"], logs.output,
                            *self.picking.message_ids.mapped("body"))
        with patch(GET) as get:
            self.picking.action_np_print_label()   # already attached: no second download
        get.assert_not_called()

    def test_network_error_hides_key(self):
        url = "https://my.novaposhta.ua/orders/printMarking100x100/orders[]/1/type/pdf/apiKey/%s" % SECRET
        error = requests.ConnectionError("Max retries exceeded with url: %s" % url)
        with patch(GET, side_effect=error), self.assertLogs(LOGGER, "WARNING") as logs:
            with self.assertRaises(UserError) as ctx:
                self.picking.action_np_print_label()
        self._assert_no_key(ctx.exception.args[0], logs.output)
        self.assertIn("apiKey/***", "\n".join(logs.output))

    def test_not_a_pdf_hides_key(self):
        page = ("<html>login apiKey/%s</html>" % SECRET).encode()
        with patch(GET, return_value=_Resp(page)), self.assertLogs(LOGGER, "WARNING") as logs:
            with self.assertRaises(UserError) as ctx:
                self.picking.action_np_print_label()
        self._assert_no_key(ctx.exception.args[0], logs.output,
                            *self.picking.message_ids.mapped("body"))
        self.assertFalse(self.env["ir.attachment"].search(
            [("res_model", "=", "stock.picking"), ("res_id", "=", self.picking.id),
             ("name", "like", "LabelShipping")]))

    def test_scrub_secret(self):
        from ..models.np_api_client import scrub_secret
        self.assertEqual(scrub_secret("a/apiKey/xyz/b?apiKey=q1&x", None), "a/apiKey/***/b?apiKey=***&x")
        self.assertEqual(scrub_secret("k=%s" % SECRET, SECRET), "k=***")


POST = "odoo.addons.delivery_novaposhta_ua.models.np_api_client.requests.post"


class _JsonResp:
    status_code = 200

    def __init__(self, payload):
        self.payload = payload

    def json(self):
        return self.payload


def _fake_cancel(status_code="1", status_text="Створено відправником", delete=None, status_error=None):
    """side_effect: NP answers getStatusDocuments with the given status, InternetDocument.delete with `delete`."""
    def fake(carrier, model, method, props=None):
        if (model, method) == ("TrackingDocument", "getStatusDocuments"):
            if status_error:
                raise UserError(status_error)
            return [{"Number": "20450000000001", "StatusCode": status_code, "Status": status_text}]
        if (model, method) == ("InternetDocument", "delete"):
            if isinstance(delete, Exception):
                raise delete
            return [{"Ref": "doc-1"}] if delete is None else delete
        raise AssertionError("unexpected call %s.%s" % (model, method))
    return fake


@tagged("post_install", "-at_install")
class TestNpCancel(NpWaybillCase):
    """Waybill cancellation (InternetDocument.delete), tracking link, orphan waybill cleanup."""

    def setUp(self):
        super().setUp()
        self.picking = self._confirmed_order().picking_ids
        with patch(CALL, side_effect=_fake_np()):
            self._validate(self.picking)

    def test_cancel_deletes_one_document(self):
        with patch(CALL, side_effect=_fake_cancel()) as call:
            self.picking.cancel_shipment()
        self.assertEqual([c.args[2] for c in call.call_args_list], ["getStatusDocuments", "delete"])
        self.assertEqual(call.call_args.args[3], {"DocumentRefs": "doc-1"})
        self.assertFalse(self.picking.carrier_tracking_ref)
        self.assertFalse(self.picking.np_ttn_number)
        self.assertFalse(self.picking.np_ttn_ref)
        self.assertEqual(self.picking.np_state, "cancelled")
        self.assertIn("20450000000001", self.picking.message_ids[0].body)

    def test_cancel_twice_no_error(self):
        with patch(CALL, side_effect=_fake_cancel()):
            self.picking.cancel_shipment()
        with patch(CALL) as call:
            self.picking.cancel_shipment()
        call.assert_not_called()
        self.assertEqual(self.picking.np_state, "cancelled")

    def test_new_waybill_after_cancel(self):
        with patch(CALL, side_effect=_fake_cancel()):
            self.picking.cancel_shipment()
        with patch(CALL, side_effect=_fake_np()):
            self.picking.send_to_shipper()
        self.assertEqual(self.picking.np_state, "created")
        self.assertEqual(self.picking.carrier_tracking_ref, "20450000000001")

    def test_cancel_refused_keeps_waybill(self):
        error = UserError("Nova Poshta error (InternetDocument.delete): Document can not be deleted")
        with patch(CALL, side_effect=_fake_cancel(delete=error)), self.assertRaises(UserError) as ctx:
            self.picking.cancel_shipment()
        self.assertNotIn("label is already printed", ctx.exception.args[0])
        self.assertEqual(self.picking.np_ttn_ref, "doc-1")
        self.assertEqual(self.picking.np_state, "created")

    def test_cancel_after_label_explains(self):
        self.env["ir.attachment"].create({
            "name": self.picking._np_label_name(None), "raw": b"%PDF",
            "res_model": "stock.picking", "res_id": self.picking.id})
        self.assertTrue(self.picking._np_label_printed())
        error = UserError("Nova Poshta error (InternetDocument.delete): Document can not be deleted")
        with patch(CALL, side_effect=_fake_cancel(delete=error)), self.assertRaises(UserError) as ctx:
            self.picking.cancel_shipment()
        self.assertIn("label is already printed", ctx.exception.args[0])
        self.assertEqual(self.picking.carrier_tracking_ref, "20450000000001")

    def test_empty_delete_answer_is_error(self):
        with patch(CALL, side_effect=_fake_cancel(delete=[])), self.assertRaises(UserError):
            self.picking.cancel_shipment()
        self.assertEqual(self.picking.np_ttn_ref, "doc-1")

    def test_cancel_blocked_in_transit(self):
        with patch(CALL, side_effect=_fake_cancel("4", "Відправлення у місті відправника")) as call:
            with self.assertRaises(UserError) as ctx:
                self.picking.cancel_shipment()
        self.assertEqual([c.args[2] for c in call.call_args_list], ["getStatusDocuments"])
        self.assertIn("already accepted for shipping", ctx.exception.args[0])
        self.assertEqual(self.picking.np_ttn_ref, "doc-1")
        self.assertEqual(self.picking.carrier_tracking_ref, "20450000000001")

    def test_cancel_button_next_to_number_blocked_too(self):
        """The same check for 'Cancel shipment' and for carrier.cancel_shipment (button by the number)."""
        with patch(CALL, side_effect=_fake_cancel("4", "Відправлення у місті відправника")):
            with self.assertRaises(UserError):
                self.picking.carrier_id.cancel_shipment(self.picking)
        self.assertEqual(self.picking.np_ttn_ref, "doc-1")

    def test_stale_local_status_is_refreshed_first(self):
        self.assertEqual(self.picking.np_state, "created")   # stale: NP already has code 4
        with patch(CALL, side_effect=_fake_cancel("4", "Відправлення у місті відправника")):
            with self.assertRaises(UserError) as ctx:
                self.picking.cancel_shipment()
        self.assertIn("Відправлення у місті відправника", ctx.exception.args[0])   # status from NP, not local

    def test_refresh_failed_tries_delete(self):
        with patch(CALL, side_effect=_fake_cancel(status_error="Nova Poshta: timeout")) as call:
            self.picking.cancel_shipment()
        self.assertEqual([c.args[2] for c in call.call_args_list], ["getStatusDocuments", "delete"])
        self.assertEqual(self.picking.np_state, "cancelled")

    def test_refresh_failed_and_np_refuses_shows_np_error(self):
        error = UserError("Nova Poshta error (InternetDocument.delete): Parcel already accepted")
        with patch(CALL, side_effect=_fake_cancel(status_error="timeout", delete=error)):
            with self.assertRaises(UserError) as ctx:
                self.picking.cancel_shipment()
        self.assertIn("Parcel already accepted", ctx.exception.args[0])
        self.assertEqual(self.picking.np_ttn_ref, "doc-1")

    def test_new_waybill_resets_old_status(self):
        with patch(CALL, side_effect=_fake_cancel("1", "Створено відправником")):
            self.picking.cancel_shipment()
        self.picking.write({"np_status_code": "2", "np_status_text": "Видалено"})
        self.assertTrue(self.picking.np_status_final)
        with patch(CALL, side_effect=_fake_np()):
            self.picking.send_to_shipper()
        self.assertEqual(self.picking.np_state, "created")
        self.assertFalse(self.picking.np_status_code)
        self.assertFalse(self.picking.np_status_text)
        self.assertFalse(self.picking.np_status_final)   # the cron polls the new waybill again
        self.assertTrue(self.picking.np_status_date)

    def test_tracking_link(self):
        self.assertEqual(self.picking.carrier_tracking_url, "https://novaposhta.ua/tracking/20450000000001")
        self.assertEqual(self.picking.sale_id.np_tracking_url, self.picking.carrier_tracking_url)
        action = self.picking.open_website_url()
        self.assertEqual(action["url"], self.picking.carrier_tracking_url)

    def test_no_tracking_link_without_waybill(self):
        with patch(CALL, side_effect=_fake_cancel()):
            self.picking.cancel_shipment()
        self.assertFalse(self.picking.carrier_tracking_url)
        self.assertFalse(self.picking.sale_id.np_tracking_url)
        self.assertIsNone(self.carrier.novaposhta_get_tracking_link(self.picking))

    def test_orphan_cleanup_registered_and_deletes(self):
        picking = self._confirmed_order().picking_ids
        self.carrier.np_api_key_test = SECRET
        before = len(self.env.cr.postrollback._funcs)
        with patch(CALL, side_effect=_fake_np()):
            self._validate(picking)
        funcs = list(self.env.cr.postrollback._funcs)[before:]
        self.assertEqual(len(funcs), 1)
        ok = _JsonResp({"success": True, "data": [{"Ref": "doc-1"}]})
        with patch(POST, return_value=ok) as post, self.assertLogs(LOGGER, "WARNING") as logs:
            funcs[0]()
        payload = post.call_args.kwargs["json"]
        self.assertEqual((payload["modelName"], payload["calledMethod"]), ("InternetDocument", "delete"))
        self.assertEqual(payload["methodProperties"], {"DocumentRefs": "doc-1"})
        self.assertNotIn(SECRET, "\n".join(logs.output))

    def test_orphan_cleanup_failure_is_logged(self):
        self.carrier.np_api_key_test = SECRET
        cleanup = self.env["np.api.client"]._np_orphan_cleanup(self.carrier, "doc-9", "2045")
        error = requests.ConnectionError("apiKey=%s" % SECRET)
        with patch(POST, side_effect=error), self.assertLogs(LOGGER, "ERROR") as logs:
            cleanup()   # must not raise
        self.assertIn("doc-9", "\n".join(logs.output))
        self.assertNotIn(SECRET, "\n".join(logs.output))
