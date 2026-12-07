"""Delivery payer / COD fee payer: delivery line, COD amount and waybill (SPEC §6)."""
from unittest.mock import patch

from odoo.tests import Form, tagged

from .test_ttn import CALL, NpWaybillCase, _fake_np

# NP answer used everywhere: delivery 75.20, COD fee 34.90, no packaging.
PRICE = [{"AssessedCost": 745, "Cost": "75.20", "CostRedelivery": "34.90", "CostPack": "0.00"}]
# (delivery payer, COD fee payer) -> NP part of the delivery line
COMBINATIONS = {
    ("Recipient", "Recipient"): 0.0,
    ("Recipient", "Sender"): 34.90,
    ("Sender", "Recipient"): 75.20,
    ("Sender", "Sender"): 110.10,
}


@tagged("post_install", "-at_install")
class TestNpPayers(NpWaybillCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._np_default_box(cls.box)

    def _wizard(self, order, payer, backward, cod=True):
        form = Form(self.env["choose.delivery.carrier"].with_context(
            default_order_id=order.id, default_carrier_id=self.carrier.id))
        form.np_city_id = self.city
        form.np_warehouse_id = self.branch
        form.np_recipient_last_name = "Шевченко"
        form.np_recipient_first_name = "Тарас"
        form.np_recipient_phone = "0671234567"   # the partner's phone is not used
        form.np_cod = cod
        form.np_payer_type = payer
        form.np_backward_payer_type = backward
        return form.save()

    def _rate(self, wiz):
        with patch(CALL, return_value=PRICE) as call:
            result = wiz._get_delivery_rate()
        self.assertFalse(result.get("error_message"))
        return call

    def _check_combination(self, payer, backward, margin=0.0):
        self.carrier.fixed_margin = margin
        order = self._order()
        goods = order._np_goods_total()
        wiz = self._wizard(order, payer, backward)
        call = self._rate(wiz)
        billed = COMBINATIONS[(payer, backward)]
        line = billed + margin if billed else 0.0
        msg = "%s / %s" % (payer, backward)
        self.assertAlmostEqual(wiz.delivery_price, line, msg=msg)
        self.assertAlmostEqual(wiz.display_price, line, msg=msg)
        # The full NP breakdown is always shown
        self.assertEqual(wiz.np_cost_delivery, 75.20)
        self.assertEqual(wiz.np_cost_cod, 34.90)
        self.assertAlmostEqual(wiz.np_cost_markup, margin if billed else 0.0, msg=msg)
        if payer == "Recipient":
            self.assertIn("75.20", wiz.np_recipient_pays_note)
            self.assertIn("recipient on receipt", wiz.np_recipient_pays_note)
        else:
            self.assertFalse(wiz.np_recipient_pays_note)
        # COD amount = goods only, never the delivery line (19.0.1.43.1): one request is enough
        expected_cod = order.currency_id.round(goods)
        self.assertAlmostEqual(wiz.np_cod_amount, expected_cod, msg=msg)
        self.assertEqual(call.call_count, 1, msg)
        last = call.call_args.args[3]["RedeliveryCalculate"]["Amount"]
        self.assertEqual(last, "%d" % round(expected_cod), msg)

        wiz.button_confirm()
        delivery_lines = order.order_line.filtered("is_delivery")
        self.assertAlmostEqual(delivery_lines.price_unit, line, msg=msg)
        self.assertAlmostEqual(order.np_cod_amount, goods, msg=msg)
        self.assertAlmostEqual(order.np_cod_amount_auto, goods, msg=msg)
        self.assertEqual(order.np_payer_type, payer)
        self.assertEqual(order.np_backward_payer_type, backward)
        self.assertEqual(order.np_cod_fee, 34.90)

        # The waybill goes out with the same payers and amount
        order.np_recipient_phone = "0671234567"
        order.action_confirm()
        picking = order.picking_ids
        with patch(CALL, side_effect=_fake_np()) as np_call:
            self._validate(picking)
        props = np_call.call_args_list[1].args[3]
        self.assertEqual(props["PayerType"], payer, msg)
        self.assertEqual(props["BackwardDeliveryData"][0]["PayerType"], backward, msg)
        self.assertEqual(props["BackwardDeliveryData"][0]["RedeliveryString"],
                         "%d" % round(goods), msg)
        # NP breakdown in the transfer is kept whoever pays
        self.assertEqual(picking.np_cod_fee, 34.90)

    def test_recipient_recipient(self):
        self._check_combination("Recipient", "Recipient")

    def test_recipient_sender(self):
        self._check_combination("Recipient", "Sender")

    def test_sender_recipient(self):
        self._check_combination("Sender", "Recipient")

    def test_sender_sender(self):
        self._check_combination("Sender", "Sender")

    def test_fixed_margin_not_added_when_nothing_billed(self):
        self._check_combination("Recipient", "Recipient", margin=10.0)

    def test_fixed_margin_added_to_billed_part(self):
        self._check_combination("Sender", "Recipient", margin=10.0)
        self._check_combination("Recipient", "Sender", margin=10.0)

    def test_wizard_defaults_from_carrier(self):
        self.carrier.write({"np_payer_type": "Sender", "np_backward_payer_type": "Sender"})
        wiz = Form(self.env["choose.delivery.carrier"].with_context(
            default_order_id=self._order().id, default_carrier_id=self.carrier.id))
        self.assertEqual(wiz.np_payer_type, "Sender")
        self.assertEqual(wiz.np_backward_payer_type, "Sender")

    def test_manual_cod_amount_kept(self):
        order = self._order()
        wiz = self._wizard(order, "Sender", "Sender")
        wiz.np_cod_amount = 999.0
        call = self._rate(wiz)
        self.assertEqual(wiz.np_cod_amount, 999.0)
        self.assertEqual(call.call_count, 1)

    def test_rate_without_wizard_uses_carrier_payers(self):
        order = self._order()
        order.write({"np_city_id": self.city.id, "np_total_weight": 2.0, "np_cod": True,
                     "np_cod_amount": 500, "np_delivery_kind": "warehouse"})
        with patch(CALL, return_value=PRICE):
            res = self.carrier.rate_shipment(order)
        self.assertTrue(res["success"])
        self.assertEqual(res["price"], 0.0)          # carrier default: Recipient / Recipient
        self.assertEqual(res["np_breakdown"]["delivery"], 75.20)
        order.np_backward_payer_type = "Sender"       # the order's own payer wins
        with patch(CALL, return_value=PRICE):
            res = self.carrier.rate_shipment(order)
        self.assertEqual(res["price"], 34.90)


@tagged("post_install", "-at_install")
class TestNpPayersExistingOrders(NpWaybillCase):
    """Orders saved before the payer fields existed keep their prices and waybill payers."""

    def _old_order(self):
        """Confirmed order as an older version left it: no payer fields, delivery line 110.10."""
        order = self._confirmed_order(cod=True)
        order._create_delivery_line(self.carrier, 110.10)
        order.np_cod_fee = 34.90
        self.assertFalse(order.np_payer_type)
        self.assertFalse(order.np_backward_payer_type)
        return order

    def test_old_order_waybill_without_migration(self):
        """Even with empty fields the waybill falls back to the carrier defaults."""
        order = self._old_order()
        total_before = order.amount_total
        with patch(CALL, side_effect=_fake_np()) as call:
            self._validate(order.picking_ids)
        props = call.call_args_list[1].args[3]
        self.assertEqual(props["PayerType"], "Recipient")
        self.assertEqual(props["BackwardDeliveryData"][0]["PayerType"], "Recipient")
        self.assertEqual(props["BackwardDeliveryData"][0]["RedeliveryString"], "700")
        self.assertEqual(order.amount_total, total_before)
        self.assertEqual(order.picking_ids.np_cod_fee, 34.90)

    def test_old_order_wizard_falls_back_to_carrier(self):
        self.carrier.write({"np_payer_type": "Sender", "np_backward_payer_type": "Sender"})
        order = self._old_order()
        line_before = order.order_line.filtered("is_delivery").price_unit
        # The core asks a rate itself when the order already has a delivery line
        with patch(CALL, return_value=PRICE):
            wiz = Form(self.env["choose.delivery.carrier"].with_context(
                default_order_id=order.id, default_carrier_id=self.carrier.id))
        self.assertEqual(wiz.np_payer_type, "Sender")
        self.assertEqual(wiz.np_backward_payer_type, "Sender")
        self.assertEqual(wiz.np_cod_amount, 700.0)  # an amount not from the rule stays as it was
        # Opening the window does not touch the order until "Add"/"Update"
        self.assertEqual(order.order_line.filtered("is_delivery").price_unit, line_before)
