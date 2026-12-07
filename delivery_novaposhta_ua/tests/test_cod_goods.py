"""Cash on delivery = goods only (19.0.1.43.1): window, waybill, hints, invoiced delivery line, waybill price."""
from unittest.mock import patch

from odoo.exceptions import UserError
from odoo.tests import Form, tagged

from .test_ttn import CALL, NpWaybillCase, _fake_np

# NP answer: delivery 105, COD fee 40, no packaging (development notes).
PRICE = [{"AssessedCost": 1000, "Cost": "105.00", "CostRedelivery": "40.00", "CostPack": "0.00"}]


class NpFeeCase(NpWaybillCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._np_default_box(cls.box)

    def _wizard(self, order, payer="Recipient", backward="Recipient", cod=True, **values):
        form = Form(self.env["choose.delivery.carrier"].with_context(
            default_order_id=order.id, default_carrier_id=self.carrier.id))
        form.np_city_id = self.city
        form.np_warehouse_id = self.branch
        form.np_recipient_last_name = "Шевченко"
        form.np_recipient_first_name = "Тарас"
        form.np_recipient_phone = "0671234567"
        form.np_cod = cod
        form.np_payer_type = payer
        if cod:
            form.np_backward_payer_type = backward
        for name, value in values.items():
            setattr(form, name, value)
        return form.save()

    def _rate(self, wiz):
        with patch(CALL, return_value=PRICE) as call:
            result = wiz._get_delivery_rate()
        self.assertFalse(result.get("error_message"))
        return call

    def _confirm(self, wiz):
        with patch(CALL, return_value=PRICE):
            wiz.button_confirm()
        return wiz.order_id

    def _ship(self, order):
        """Confirm the order and validate its delivery: the props of InternetDocument.save."""
        if order.state != "sale":
            order.action_confirm()
        with patch(CALL, side_effect=_fake_np()) as call:
            self._validate(order.picking_ids)
        return call.call_args_list[-1].args[3]


@tagged("post_install", "-at_install")
class TestNpCodGoodsOnly(NpFeeCase):
    """The cash on delivery amount is the goods of the order, never the delivery line (any payer)."""

    def test_sender_pays_cod_is_goods(self):
        order = self._order()
        goods = order.currency_id.round(order._np_goods_total())
        wiz = self._wizard(order, payer="Sender")
        call = self._rate(wiz)
        self.assertEqual(call.call_count, 1)
        self.assertAlmostEqual(wiz.np_cod_amount, goods)
        self.assertEqual(call.call_args.args[3]["RedeliveryCalculate"]["Amount"], "%d" % round(goods))
        self._confirm(wiz)
        self.assertAlmostEqual(order.np_cod_amount, goods)
        props = self._ship(order)
        self.assertEqual(props["BackwardDeliveryData"][0]["RedeliveryString"], "%d" % round(goods))
        # the declared value by default is the goods too: never below the cash on delivery
        self.assertEqual(props["Cost"], "%d" % round(goods))

    def test_manual_amount_kept_in_window_and_waybill(self):
        order = self._order()
        wiz = self._wizard(order, payer="Sender")
        wiz.np_cod_amount = 500.0
        self._rate(wiz)
        self.assertEqual(wiz.np_cod_amount, 500.0)
        self._confirm(wiz)
        self.assertTrue(order._np_cod_amount_is_manual())
        order.order_line[0].product_uom_qty += 1
        props = self._ship(order)
        self.assertEqual(props["BackwardDeliveryData"][0]["RedeliveryString"], "500")

    def test_waybill_takes_goods_of_now(self):
        """The order changed after the window: an automatic amount becomes the goods total of now."""
        order = self._order()
        self._confirm(self._wizard(order))
        old = order.np_cod_amount
        order.action_confirm()
        order.order_line.filtered(lambda l: not l.is_delivery)[0].product_uom_qty += 1
        goods = order.currency_id.round(order._np_goods_total())
        self.assertGreater(goods, old)
        props = self._ship(order)
        self.assertEqual(props["BackwardDeliveryData"][0]["RedeliveryString"], "%d" % round(goods))
        self.assertAlmostEqual(order.np_cod_amount, goods)
        # the declared value filled in by the window follows as well (never below the COD amount)
        self.assertEqual(props["Cost"], "%d" % round(goods))
        picking = order.picking_ids.filtered("np_ttn_number")
        self.assertTrue(any("goods total" in (m.body or "") for m in picking.message_ids))

    def test_old_order_without_auto_amount_kept(self):
        """No remembered automatic amount (orders before 19.0.1.43.1): the waybill takes the order's amount."""
        order = self._confirmed_order(cod=True)
        self.assertFalse(order.np_cod_amount_auto)
        props = self._ship(order)
        self.assertEqual(props["BackwardDeliveryData"][0]["RedeliveryString"], "700")

    def test_amount_of_created_waybill_not_changed_by_window(self):
        order = self._confirmed_order(cod=True)
        order.np_declared_value = 1000
        self._ship(order)
        wiz = Form(self.env["choose.delivery.carrier"].with_context(
            default_order_id=order.id, default_carrier_id=self.carrier.id,
            carrier_recompute=True)).save()
        self.assertFalse(wiz._np_cod_amount_is_auto())
        self._rate(wiz)
        self.assertEqual(wiz.np_cod_amount, 700.0)

    def test_declared_value_below_cod_blocks_save(self):
        order = self._confirmed_order(cod=True)
        order.write({"np_cod_amount": 900.0, "np_declared_value": 500.0})
        with patch(CALL, side_effect=_fake_np()) as call, self.assertRaisesRegex(UserError, "declared value"):
            self._validate(order.picking_ids)
        self.assertNotIn(("InternetDocument", "save"), [c.args[1:3] for c in call.call_args_list])

    def test_goods_total_without_down_payment(self):
        order = self._order()
        goods = order._np_goods_total()
        self.env["sale.order.line"].create({
            "order_id": order.id, "product_id": self.light.id, "name": "Down payment",
            "price_unit": 100.0, "product_uom_qty": 0, "is_downpayment": True})
        self.assertAlmostEqual(order._np_goods_total(), goods)


@tagged("post_install", "-at_install")
class TestNpInvoicedLineAndCodHints(NpFeeCase):
    """An invoiced delivery line is never changed; hints when the COD amount is not the goods total."""

    def _reopen(self, order):
        with patch(CALL, return_value=PRICE):
            return Form(self.env["choose.delivery.carrier"].with_context(
                default_order_id=order.id, default_carrier_id=self.carrier.id, carrier_recompute=True))

    def _invoiced_case3(self):
        order = self._order()
        wiz = self._wizard(order, payer="Sender", cod=False)
        self._rate(wiz)
        self._confirm(wiz)
        order.action_confirm()
        order._create_invoices()
        line = order.order_line.filtered("is_delivery")
        self.assertEqual(line.qty_invoiced, 1.0)
        self.assertEqual(line.price_unit, 105.0)
        return order, line

    def test_invoiced_line_kept(self):
        order, line = self._invoiced_case3()
        form = self._reopen(order)
        self.assertIn("already invoiced", form.np_invoiced_warning)
        with patch(CALL, return_value=PRICE):
            form.np_payer_type = "Recipient"       # the line would become 0 (the window recalculates)
            wiz = form.save()
        self._rate(wiz)
        self.assertEqual(wiz.delivery_price, 0.0)
        self._confirm(wiz)                         # no error of the core
        self.assertEqual(order.order_line.filtered("is_delivery"), line)
        self.assertEqual(line.price_unit, 105.0)
        self.assertEqual(order.np_payer_type, "Recipient")    # the NP data of the order are saved
        self.assertTrue(any("already invoiced" in (m.body or "") for m in order.message_ids))

    def test_not_invoiced_no_warning(self):
        order = self._order()
        self._confirm(self._wizard(order))
        self.assertFalse(self._reopen(order).np_invoiced_warning)

    def test_order_hint_auto_amount(self):
        order = self._order()
        self._confirm(self._wizard(order))
        self.assertFalse(order.np_cod_hint)
        order.order_line.filtered(lambda l: not l.is_delivery)[0].product_uom_qty += 1
        self.assertIn("will take the goods total", order.np_cod_hint)

    def test_order_hint_manual_amount(self):
        order = self._order()
        wiz = self._wizard(order)
        wiz.np_cod_amount = 500.0
        self._rate(wiz)
        self.assertIn("typed by hand", wiz.np_cod_hint)
        self._confirm(wiz)
        self.assertIn("typed by hand", order.np_cod_hint)

    def test_waybill_hint(self):
        """A waybill made before 19.0.1.43.1 (COD = goods + delivery): the hint, nothing changes by itself."""
        order = self._confirmed_order(cod=True)
        order.write({"np_declared_value": 5000, "np_cod_amount": order._np_goods_total() + 105})
        self._ship(order)
        self.assertIn(order.np_ttn_number, order.np_cod_hint)
        form = self._reopen(order)
        self.assertIn("does not change by itself", form.np_cod_hint)




@tagged("post_install", "-at_install")
class TestNpWaybillPrice(NpFeeCase):
    """Price of the waybill for the core (invoice policy 'Real cost'): the rule of the delivery line
    (SPEC §6а), margin 10."""

    def setUp(self):
        super().setUp()
        self.carrier.fixed_margin = 10.0

    def _shipped(self, payer, cod, backward="Recipient", real=False):
        if real:
            self.carrier.invoice_policy = "real"
        order = self._order()
        wiz = self._wizard(order, payer=payer, backward=backward, cod=cod)
        self._rate(wiz)
        self._confirm(wiz)
        order.np_declared_value = 2000
        self._ship(order)
        return order, order.picking_ids.filtered("np_ttn_number"), order.order_line.filtered("is_delivery")

    def test_real_recipient_pays_line_stays_zero(self):
        """Before 19.0.1.43.1 the line got CostOnSite + margin although the recipient pays NP."""
        _order, picking, line = self._shipped("Recipient", cod=True, real=True)
        self.assertEqual(picking.carrier_price, 0.0)
        self.assertEqual(line.price_unit, 0.0)

    def test_real_sender_pays_waybill_price(self):
        _order, picking, line = self._shipped("Sender", cod=False, real=True)
        self.assertAlmostEqual(picking.carrier_price, 85.2)       # CostOnSite 75.20 + margin
        self.assertAlmostEqual(line.price_unit, 85.2)

    def test_real_sender_pays_cod_fee(self):
        _order, picking, line = self._shipped("Recipient", cod=True, backward="Sender", real=True)
        self.assertAlmostEqual(picking.carrier_price, 50.0)       # COD fee 40 + margin
        self.assertAlmostEqual(line.price_unit, 50.0)

    def test_estimated_line_as_before(self):
        """Invoice policy 'Estimated': the line is the rate as before (Sender: delivery + margin)."""
        order, _picking, line = self._shipped("Sender", cod=False)
        self.assertAlmostEqual(line.price_unit, 115.0)

    def test_cod_with_sender_line_kept_cod_goods(self):
        """Known behaviour: COD + sender pays -> the delivery line stays (D + margin), COD = goods only."""
        order, _picking, line = self._shipped("Sender", cod=True)
        self.assertAlmostEqual(line.price_unit, 115.0)
        self.assertAlmostEqual(order.np_cod_amount, order.currency_id.round(order._np_goods_total()))
