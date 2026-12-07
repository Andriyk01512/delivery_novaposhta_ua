"""Partial shipment with cash on delivery (19.0.1.59.0): the Money element and its fee go with the first live
waybill of the order only, like the return of documents; a cancelled first waybill gives it back."""
from unittest.mock import patch

from odoo.tests import Form, tagged

from ..models import np_utils
from .test_ttn import CALL, NpWaybillCase, _fake_np

MONEY = {"PayerType": "Recipient", "CargoType": "Money", "RedeliveryString": "700"}


@tagged("post_install", "-at_install")
class TestPartialCod(NpWaybillCase):

    def _partial(self, cod=True, docs=False, **vals):
        order = self._confirmed_order(cod=cod)
        order.write(dict({"np_declared_value": 1000}, **vals))
        if docs:
            order.write({"np_return_docs": True, "np_return_docs_description": "Акт",
                         "np_return_docs_payer": "Recipient"})
        first = order.picking_ids
        first.move_ids[0].quantity = 1   # one of two: the rest goes to a backorder
        first.move_ids[1].quantity = first.move_ids[1].product_uom_qty
        first.move_ids.picked = True
        with patch(CALL, side_effect=_fake_np()) as call:
            action = first.button_validate()
            Form(self.env["stock.backorder.confirmation"].with_context(action["context"])).save().process()
        second = order.picking_ids - first
        return order, first, second, call.call_args_list[-1].args[3]

    def _send_second(self, second):
        with patch(CALL, side_effect=_fake_np()) as call:
            self._validate(second)
        return call.call_args_list[-1].args[3]

    def test_second_waybill_without_cod(self):
        order, first, second, props = self._partial()
        self.assertEqual(props["BackwardDeliveryData"], [MONEY])
        self.assertEqual(first.np_cod_state, "pending")
        # before the second waybill: the yellow notes of the transfer and of the window
        self.assertIn("went with the first waybill of the order (20450000000001)", second.np_cod_note)
        self.assertIn("20450000000001", order._np_cod_note())
        self.assertFalse(first.np_cod_note)
        wizard = self.env["choose.delivery.carrier"].create({"order_id": order.id, "carrier_id": self.carrier.id})
        self.assertTrue(wizard.np_cod)
        self.assertIn("20450000000001", wizard.np_cod_waybill_note)
        sent = self._send_second(second)
        self.assertNotIn("BackwardDeliveryData", sent)
        self.assertEqual(second.np_cod_state, "none")
        self.assertEqual(second.np_cod_fee, 0.0)
        self.assertFalse(second.np_cod_note)
        self.assertTrue(any("this waybill is made without it" in str(body or "")
                            for body in second.message_ids.mapped("body")))
        # the order shows the cash on delivery of the waybill that carries it, not of the last one
        self.assertEqual(order.np_cod_state, "pending")
        # no false difference about the cash on delivery for the waybill without it
        self.assertNotIn("cod", [row["key"] for row in second._np_order_waybill_diff()])
        self.assertNotIn("cod", [row["key"] for row in first._np_order_waybill_diff()])

    def test_cod_fee_only_in_the_first_waybill(self):
        order, first, second, _props = self._partial(np_backward_payer_type="Sender", np_cod_fee=25.0)
        self._send_second(second)
        self.assertEqual(first.np_cod_fee, 25.0)
        self.assertEqual(second.np_cod_fee, 0.0)
        self.assertEqual(self.carrier._np_exact_price(order, first), 25.0)
        self.assertEqual(self.carrier._np_exact_price(order, second), 0.0)

    def test_first_waybill_cancelled_next_one_has_cod(self):
        order, first, second, _props = self._partial()
        first.np_state = "cancelled"   # cancelled in Odoo, or deleted by NP (status 2)
        self.assertFalse(second.np_cod_note)
        self.assertFalse(order._np_cod_note())
        sent = self._send_second(second)
        self.assertEqual(sent["BackwardDeliveryData"], [MONEY])
        self.assertEqual(second.np_cod_state, "pending")

    def test_without_cod_nothing_changes(self):
        order, first, second, props = self._partial(cod=False)
        self.assertNotIn("BackwardDeliveryData", props)
        self.assertFalse(second.np_cod_note)
        sent = self._send_second(second)
        self.assertNotIn("BackwardDeliveryData", sent)
        self.assertEqual((first.np_cod_state, second.np_cod_state), ("none", "none"))

    def test_documents_and_money_both_in_the_first_waybill_only(self):
        order, first, second, props = self._partial(docs=True)
        self.assertEqual(np_utils.backward_item(props, "Money"), MONEY)
        self.assertTrue(np_utils.backward_item(props, "Documents"))
        self.assertTrue(second.np_cod_note)
        self.assertTrue(second.np_return_docs_note)
        sent = self._send_second(second)
        self.assertNotIn("BackwardDeliveryData", sent)
        diff = [row["key"] for row in second._np_order_waybill_diff()]
        self.assertNotIn("cod", diff)
        self.assertNotIn("return_docs", diff)

    def test_shared_rule_of_the_first_live_waybill(self):
        order, first, _second, _props = self._partial(docs=True)
        self.assertEqual(order._np_cod_picking(), first)
        self.assertEqual(order._np_return_docs_picking(), first)
        self.assertFalse(order._np_cod_picking(exclude=first))
        self.assertEqual(order._np_backward_picking("Money"), first)
