"""Return of documents (Зворотна доставка документів, 19.0.1.56.0) and the BackwardDeliveryData
elements found by CargoType (cash on delivery is the Money element, never the first one)."""
import json
from unittest.mock import patch

from odoo.exceptions import UserError
from odoo.tests import Form, tagged

from ..models import np_constants as const
from ..models import np_utils
from ..models.np_api_client import NpApiError
from .test_ttn import CALL, NpWaybillCase, _fake_np
from .test_update import NpWindowCase, _FakeNp

MONEY = {"PayerType": "Recipient", "CargoType": "Money", "RedeliveryString": "700"}
DOCS = {"PayerType": "Sender", "CargoType": "Documents", "RedeliveryString": "Документи"}


@tagged("post_install", "-at_install")
class TestBackwardItems(NpWaybillCase):
    """Step 1: cash on delivery is looked up by CargoType Money."""

    def test_backward_item_by_cargo_type(self):
        props = {"BackwardDeliveryData": [DOCS, MONEY]}
        self.assertEqual(np_utils.backward_item(props, "Money"), MONEY)
        self.assertEqual(np_utils.backward_item(props, "Documents"), DOCS)
        self.assertFalse(np_utils.backward_item({}, "Money"))

    def test_cod_amount_ignores_documents(self):
        self.assertEqual(np_utils.cod_amount({"BackwardDeliveryData": [DOCS, MONEY]}), "700")
        self.assertFalse(np_utils.cod_amount({"BackwardDeliveryData": [DOCS]}))
        self.assertFalse(np_utils.cod_amount({}))

    def test_documents_alone_is_not_cash_on_delivery(self):
        """A waybill with the return of documents only: no 'Expected' money, final on receipt."""
        picking = self._confirmed_order().picking_ids
        with patch(CALL, side_effect=_fake_np()):
            self._validate(picking)
        payload = picking._np_payload_dict()
        payload["BackwardDeliveryData"] = [DOCS]
        picking.np_doc_payload = json.dumps(payload)
        self.assertFalse(picking._np_has_cod())
        self.assertFalse(picking._np_waybill_cod(payload))
        picking._np_apply_status("9", "x")
        self.assertTrue(picking.np_status_final)
        self.assertEqual(picking.np_cod_state, "none")

    def test_money_after_documents_is_cash_on_delivery(self):
        order = self._confirmed_order(cod=True)
        picking = order.picking_ids
        with patch(CALL, side_effect=_fake_np()):
            self._validate(picking)
        payload = picking._np_payload_dict()
        payload["BackwardDeliveryData"] = [DOCS] + payload["BackwardDeliveryData"]
        picking.np_doc_payload = json.dumps(payload)
        self.assertTrue(picking._np_has_cod())
        self.assertEqual(picking._np_waybill_cod(payload), "700")
        picking._np_apply_status("9", "x")
        self.assertFalse(picking.np_status_final)
        self.assertEqual(picking.np_cod_state, "pending")


def _docs(payer="Recipient", text="Documents"):
    return {"PayerType": payer, "CargoType": "Documents", "RedeliveryString": text}


@tagged("post_install", "-at_install")
class TestReturnDocsWindow(NpWindowCase):
    """Step 2: the service in the 'Add shipping method' window, the order and InternetDocument.save."""

    def _new_order(self, **vals):
        """An order with the Nova Poshta data and no waybill yet."""
        order = self._confirmed_order()
        order.write(vals)
        return order

    def _new_window(self, order, **vals):
        with patch(CALL, side_effect=_FakeNp({})):
            form = Form(self.env["choose.delivery.carrier"].with_context(
                default_order_id=order.id, default_carrier_id=self.carrier.id))
            for name, value in vals.items():
                setattr(form, name, value)
            return form.save()

    def test_off_by_default(self):
        order = self._new_order()
        self.assertFalse(order.np_return_docs)
        wiz = self._new_window(order)
        self.assertFalse(wiz.np_return_docs)
        self.assertEqual((wiz.np_return_docs_description, wiz.np_return_docs_payer), ("Documents", "Recipient"))
        self.assertFalse(wiz.np_return_docs_text)
        self.assertFalse(wiz.np_return_docs_missing)

    def test_on_shows_line_counter_and_saves_snapshot(self):
        order = self._new_order()
        wiz = self._new_window(order, np_return_docs=True)
        self.assertEqual(wiz.np_return_docs_counter, "9 / 100")
        self.assertEqual(wiz.np_return_docs_text, "Return delivery of documents, payer — Parcel recipient")
        wiz.np_return_docs_payer = "Sender"
        self.assertEqual(wiz.np_return_docs_text, "Return delivery of documents, payer — Parcel sender")
        wiz.np_return_docs_description = "  Акт   і накладна "
        wiz._np_save_to_order()
        self.assertEqual((order.np_return_docs, order.np_return_docs_description, order.np_return_docs_payer),
                         (True, "Акт і накладна", "Sender"))
        again = self._new_window(order)   # opened again: the snapshot of the order
        self.assertEqual((again.np_return_docs, again.np_return_docs_description, again.np_return_docs_payer),
                         (True, "Акт і накладна", "Sender"))

    def test_off_clears_description(self):
        order = self._new_order(np_return_docs=True, np_return_docs_description="Акт",
                                np_return_docs_payer="Sender")
        wiz = self._new_window(order, np_return_docs=False)
        wiz._np_save_to_order()
        self.assertFalse(order.np_return_docs)
        self.assertFalse(order.np_return_docs_description)
        self.assertEqual(self._new_window(order).np_return_docs_description, "Documents")

    def test_empty_description_refused(self):
        order = self._new_order()
        wiz = self._new_window(order, np_return_docs=True, np_return_docs_description="   ")
        self.assertTrue(wiz.np_return_docs_missing)
        with self.assertRaisesRegex(UserError, "Enter the description of the documents for the return delivery"):
            wiz.button_confirm()
        self.assertFalse(order.np_return_docs)

    def test_description_limit(self):
        self.assertEqual(self.env["sale.order"]._fields["np_return_docs_description"].size, 100)

    def _sent(self, cod=False, **order_vals):
        order = self._confirmed_order(cod=cod)
        order.write(dict({"np_declared_value": 1000}, **order_vals))
        with patch(CALL, side_effect=_fake_np()) as call:
            self._validate(order.picking_ids)
        return call.call_args_list[-1].args[3], order.picking_ids

    def test_save_documents_only(self):
        props, picking = self._sent(np_return_docs=True, np_return_docs_description="Акт",
                                    np_return_docs_payer="Sender")
        self.assertEqual(props["BackwardDeliveryData"], [_docs("Sender", "Акт")])
        self.assertFalse(picking._np_has_cod())
        self.assertEqual(picking.np_cod_state, "none")

    def test_save_money_and_documents_in_one_array(self):
        props, picking = self._sent(cod=True, np_return_docs=True, np_return_docs_description="Акт",
                                    np_return_docs_payer="Recipient")
        self.assertEqual(props["BackwardDeliveryData"], [MONEY, _docs("Recipient", "Акт")])
        self.assertTrue(picking._np_has_cod())
        self.assertEqual(picking.np_cod_state, "pending")

    def test_save_without_service(self):
        props, _p = self._sent(cod=True)
        self.assertEqual(props["BackwardDeliveryData"], [MONEY])
        props, _p = self._sent()
        self.assertNotIn("BackwardDeliveryData", props)

    def test_save_refuses_empty_description(self):
        order = self._confirmed_order()
        order.write({"np_return_docs": True, "np_return_docs_description": False})
        with patch(CALL, side_effect=_fake_np()) as call, \
                self.assertRaisesRegex(UserError, "Enter the description of the documents"):
            self._validate(order.picking_ids)
        self.assertNotIn(("InternetDocument", "save"), [c.args[1:3] for c in call.call_args_list])

    def test_description_key_is_one_constant(self):
        with patch.object(const, "RETURN_DOCS_DESCRIPTION_KEY", "Description"):
            self.assertEqual(np_utils.return_docs_item("Sender", "Акт"),
                             {"PayerType": "Sender", "CargoType": "Documents", "Description": "Акт"})


@tagged("post_install", "-at_install")
class TestReturnDocsReconciliation(NpWaybillCase):
    """The check after update: no false mismatch for the return of documents."""

    def test_documents_alone(self):
        props = {"BackwardDeliveryData": [DOCS]}
        for row in ({"Redelivery": "1", "RedeliverySum": "0"}, {"Redelivery": "0", "RedeliverySum": "0"},
                    {"Redelivery": "1"}):
            self.assertEqual(np_utils.waybill_row_diff(row, props), {}, row)
            self.assertTrue(np_utils.cod_row_matches(row, props), row)
        self.assertFalse(np_utils.cod_row_matches({"Redelivery": "1", "RedeliverySum": "700"}, props))
        self.assertFalse(np_utils.cod_row_matches({}, props))

    def test_money_and_documents(self):
        props = {"BackwardDeliveryData": [DOCS, MONEY]}
        diff = np_utils.waybill_row_diff({"Redelivery": "1", "RedeliverySum": "700"}, props)
        self.assertTrue(all(item["ok"] for item in diff.values()))
        self.assertTrue(np_utils.cod_row_matches({"Redelivery": "1", "RedeliverySum": "700"}, props))
        self.assertFalse(np_utils.cod_row_matches({"Redelivery": "1", "RedeliverySum": "0"}, props))

    def test_cash_on_delivery_as_before(self):
        props = {"BackwardDeliveryData": [MONEY]}
        self.assertTrue(np_utils.cod_row_matches({"Redelivery": "1", "RedeliverySum": "700"}, props))
        self.assertFalse(np_utils.cod_row_matches({"Redelivery": "0", "RedeliverySum": "0"}, props))
        self.assertTrue(np_utils.cod_row_matches({"Redelivery": "0", "RedeliverySum": "0"}, {}))
        self.assertFalse(np_utils.cod_row_matches({"Redelivery": "1", "RedeliverySum": "0"}, {}))
        diff = np_utils.waybill_row_diff({"Redelivery": "1", "RedeliverySum": "0"}, {})
        self.assertFalse(diff["Redelivery"]["ok"])


@tagged("post_install", "-at_install")
class TestReturnDocsUpdate(NpWindowCase):
    """Step 3: 'Change waybill' sends the whole BackwardDeliveryData by InternetDocument.update."""

    def _docs_picking(self, cod=False, payer="Recipient", text="Акт"):
        order = self._confirmed_order(cod=cod)
        order.write({"np_declared_value": 1000, "np_return_docs": True,
                     "np_return_docs_description": text, "np_return_docs_payer": payer})
        picking = order.picking_ids
        with patch(CALL, side_effect=_fake_np()):
            self._validate(picking)
        return picking

    def test_switched_on(self):
        wiz, result, fake = self._update(np_return_docs=True)
        self.assertEqual(fake.sent["BackwardDeliveryData"], [_docs()])
        self.assertTrue(self.order.np_return_docs)
        self.assertEqual(self.picking._np_payload_dict()["BackwardDeliveryData"], [_docs()])
        self.assertEqual(result["params"]["type"], "success")   # Redelivery of documents: no cod problem
        self.assertIn("Return delivery of documents: No → Yes, payer — Parcel recipient: «Documents»",
                      self._note())

    def test_status_line_lists_the_change(self):
        wiz = self._window(np_return_docs=True, np_return_docs_payer="Sender")
        self.assertEqual(wiz.np_waybill_status, "update")
        self.assertIn("Return delivery of documents: No → Yes, payer — Parcel sender: «Documents»",
                      wiz.np_waybill_status_text)

    def test_switched_off_keeps_money(self):
        picking = self._docs_picking(cod=True)
        old = picking._np_payload_dict()
        self.assertEqual(old["BackwardDeliveryData"], [MONEY, _docs(text="Акт")])
        _w, _r, fake = self._update(_FakeNp(old), order=picking.sale_id, np_return_docs=False)
        self.assertEqual(fake.sent["BackwardDeliveryData"], [MONEY])
        self.assertFalse(picking.sale_id.np_return_docs)
        self.assertTrue(picking._np_has_cod())

    def test_payer_and_description_changed_keep_money(self):
        picking = self._docs_picking(cod=True)
        old = picking._np_payload_dict()
        _w, _r, fake = self._update(_FakeNp(old), order=picking.sale_id, np_return_docs_payer="Sender",
                                    np_return_docs_description="Договір")
        self.assertEqual(fake.sent["BackwardDeliveryData"], [MONEY, _docs("Sender", "Договір")])
        self.assertEqual(picking.sale_id.np_return_docs_description, "Договір")

    def test_money_off_keeps_documents(self):
        picking = self._docs_picking(cod=True)
        old = picking._np_payload_dict()
        _w, result, fake = self._update(_FakeNp(old), order=picking.sale_id, np_cod=False)
        self.assertEqual(fake.sent["BackwardDeliveryData"], [_docs(text="Акт")])
        self.assertFalse(picking._np_has_cod())
        self.assertEqual(picking.np_cod_state, "none")
        self.assertEqual(result["params"]["type"], "success")

    def test_empty_description_invalid(self):
        wiz = self._window(np_return_docs=True, np_return_docs_description=" ")
        self.assertEqual(wiz.np_waybill_status, "invalid")
        self.assertIn("Enter the description of the documents", wiz.np_waybill_status_text)
        fake = _FakeNp(self.old)
        with patch(CALL, side_effect=fake), self.assertRaisesRegex(UserError, "Enter the description"):
            wiz.button_confirm()
        self.assertIsNone(fake.sent)

    def test_refusal_changes_nothing(self):
        refuse = NpApiError("Nova Poshta error (InternetDocument.update): BackwardDeliveryData is invalid",
                            ["99999999999"], np_text="BackwardDeliveryData is invalid")
        before = self.picking.np_doc_payload
        wiz, result, _f = self._update(_FakeNp(self.old, update=refuse), np_return_docs=True)
        error = self._reopened(wiz, result)
        self.assertIn("Nova Poshta answer: BackwardDeliveryData is invalid (codes 99999999999)", error)
        self.assertEqual(self.picking.np_doc_payload, before)
        self.assertFalse(self.order.np_return_docs)

    def test_view_only_read_only_from_snapshot(self):
        picking = self._docs_picking(payer="Sender")
        self.carrier.np_allow_edit = False
        with patch(CALL, side_effect=_FakeNp(picking._np_payload_dict())):
            form = self._form(picking.sale_id)
            self.assertTrue(form.np_return_docs)
            self.assertEqual((form.np_return_docs_description, form.np_return_docs_payer), ("Акт", "Sender"))
            with self.assertRaises(AssertionError):
                form.np_return_docs = False
            with self.assertRaises(AssertionError):
                form.np_return_docs_payer = "Recipient"
            wiz = form.save()
        self.assertTrue(wiz.np_view_only)


@tagged("post_install", "-at_install")
class TestReturnDocsPartial(NpWaybillCase):
    """Step 4: a partial shipment, the return of documents only in the first waybill."""

    def _partial(self):
        order = self._confirmed_order(cod=True)
        order.write({"np_declared_value": 1000, "np_return_docs": True,
                     "np_return_docs_description": "Акт", "np_return_docs_payer": "Recipient"})
        first = order.picking_ids
        first.move_ids[0].quantity = 1   # one of two: the rest goes to a backorder
        first.move_ids[1].quantity = first.move_ids[1].product_uom_qty
        first.move_ids.picked = True
        with patch(CALL, side_effect=_fake_np()) as call:
            action = first.button_validate()
            Form(self.env["stock.backorder.confirmation"].with_context(action["context"])).save().process()
        second = order.picking_ids - first
        return order, first, second, call.call_args_list[-1].args[3]

    def test_second_waybill_without_documents(self):
        order, first, second, props = self._partial()
        self.assertEqual(props["BackwardDeliveryData"], [MONEY, _docs(text="Акт")])
        self.assertEqual(len(second), 1)
        self.assertIn("went with the first waybill of the order (20450000000001)", second.np_return_docs_note)
        self.assertIn("goes only with the first waybill", order._np_return_docs_note())
        self.assertFalse(first.np_return_docs_note)
        with patch(CALL, side_effect=_fake_np()) as call:
            self._validate(second)
        sent = call.call_args_list[-1].args[3]
        # 19.0.1.59.0: the cash on delivery also went with the first waybill (tests/test_partial_cod.py)
        self.assertNotIn("BackwardDeliveryData", sent)
        self.assertFalse(second.np_return_docs_note)
        # the order compared with the second waybill: no false difference about the documents
        self.assertNotIn("return_docs", [row["key"] for row in second._np_order_waybill_diff()])

    def test_first_waybill_cancelled_next_one_has_documents(self):
        order, first, second, _props = self._partial()
        first.np_state = "cancelled"
        self.assertFalse(second.np_return_docs_note)
        with patch(CALL, side_effect=_fake_np()) as call:
            self._validate(second)
        self.assertEqual(call.call_args_list[-1].args[3]["BackwardDeliveryData"], [MONEY, _docs(text="Акт")])
