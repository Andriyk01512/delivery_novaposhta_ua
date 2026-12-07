from unittest.mock import patch

from odoo import fields
from odoo.tests import Form, tagged

from .common import NpOrderCase

CALL = "odoo.addons.delivery_novaposhta_ua.models.np_api_client.NpApiClient.call"


def _price(cost="75.20", cod="34.90", pack="0.00"):
    return [{"AssessedCost": 745, "Cost": cost, "CostRedelivery": cod, "CostPack": pack}]


@tagged("post_install", "-at_install")
class TestNpRate(NpOrderCase):
    """Rate calculation. The API is mocked; numbers are the example of the specification."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.sender_city = cls.env["np.city"].create({"ref": "city-s", "name": "Київ"})
        # Sender pays everything: the whole NP price goes to the delivery line (payers: test_payers.py)
        cls._np_default_box(cls.box)
        cls.carrier.write({"np_sender_city_id": cls.sender_city.id,
                           "np_payer_type": "Sender", "np_backward_payer_type": "Sender"})
        cls.pack = cls.env["stock.package.type"].create({
            "name": "NP pack", "package_carrier_type": "novaposhta", "np_pack_ref": "pack-1",
            "packaging_length": 400, "width": 300, "height": 200, "base_weight": 0.2,
        })

    def _wizard(self, order=None, cod=False, kind="own"):
        order = order or self._order()
        form = Form(self.env["choose.delivery.carrier"].with_context(
            default_order_id=order.id, default_carrier_id=self.carrier.id))
        form.np_city_id = self.city
        form.np_warehouse_id = self.branch
        form.np_recipient_last_name = "Шевченко"
        form.np_recipient_first_name = "Тарас"
        form.np_recipient_phone = "0671234567"   # the partner's phone is not used
        if kind == "np":
            form.np_packaging_kind = "np"
            form.np_package_type_id = self.pack
        form.np_cod = cod
        return form.save()

    def _rate(self, wiz, answer=None):
        with patch(CALL, return_value=answer or _price()) as call:
            result = wiz._get_delivery_rate()
        return result, call

    def test_without_cod(self):
        wiz = self._wizard(cod=False)
        result, call = self._rate(wiz)
        self.assertFalse(result.get("error_message"))
        self.assertEqual(wiz.np_cost_delivery, 75.20)
        self.assertEqual(wiz.np_cost_cod, 0.0)  # NP sends the fee anyway; it is not shown
        self.assertEqual(wiz.np_cost_markup, 0.0)
        self.assertEqual(wiz.display_price, 75.20)
        props = call.call_args.args[3]
        self.assertNotIn("RedeliveryCalculate", props)
        self.assertEqual(props["CitySender"], "city-s")
        self.assertEqual(props["CityRecipient"], "city-1")
        self.assertEqual(props["ServiceType"], "WarehouseWarehouse")
        seat = props["OptionsSeat"][0]
        self.assertEqual(seat["weight"], "4.600")
        self.assertEqual(seat["volumetricLength"], "30")
        self.assertEqual(seat["volumetricVolume"], "0.006000")
        self.assertNotIn("packRef", seat)

    def test_with_cod(self):
        wiz = self._wizard(cod=True)
        _result, call = self._rate(wiz)
        self.assertEqual(wiz.np_cost_cod, 34.90)
        self.assertEqual(wiz.display_price, 110.10)
        self.assertEqual(call.call_args.args[3]["RedeliveryCalculate"]["CargoType"], "Money")

    def test_cod_fee_saved_to_order(self):
        """The COD fee of the calculation is kept on the order; without COD it is zero."""
        order = self._order()
        wiz = self._wizard(order=order, cod=True)
        with patch(CALL, return_value=_price()):
            wiz.update_price()
        self.assertEqual(order.np_cod_fee, 34.90)
        self.assertEqual(wiz.np_cost_cod, 34.90)
        wiz.button_confirm()
        self.assertEqual(order.np_cod_fee, 34.90)
        wiz.np_cod = False
        with patch(CALL, return_value=_price()):
            wiz.update_price()
        self.assertEqual(order.np_cod_fee, 0.0)

    def test_markup(self):
        self.carrier.fixed_margin = 10
        wiz = self._wizard(cod=True)
        self._rate(wiz)
        self.assertEqual(wiz.np_cost_markup, 10.0)
        self.assertEqual(wiz.display_price, 120.10)

    def test_np_packaging(self):
        wiz = self._wizard(kind="np")
        _result, call = self._rate(wiz, _price(pack="10.00"))
        self.assertEqual(wiz.np_cost_pack, 10.0)
        self.assertEqual(wiz.display_price, 85.20)
        seat = call.call_args.args[3]["OptionsSeat"][0]
        self.assertEqual(seat["packRef"], "pack-1")
        self.assertEqual(seat["volumetricWidth"], "30")

    def test_other_currency(self):
        usd = self.env.ref("base.USD")
        uah = self.env["res.currency"].with_context(active_test=False).search([("name", "=", "UAH")])
        usd.active = uah.active = True
        company = self.env.company
        today = fields.Date.today()
        for cur, rate in ((usd, 1.0), (uah, 40.0)):
            self.env["res.currency.rate"].create(
                {"currency_id": cur.id, "rate": rate, "name": today, "company_id": company.id})
        pricelist = self.env["product.pricelist"].create({"name": "USD", "currency_id": usd.id})
        order = self._order()
        order.pricelist_id = pricelist
        wiz = self._wizard(order=order, cod=True)
        self._rate(wiz, _price(cost="80", cod="40"))
        self.assertEqual(wiz.np_cost_delivery, 2.0)
        self.assertEqual(wiz.np_cost_cod, 1.0)
        self.assertEqual(wiz.display_price, 3.0)

    def _uah(self, active=True, rate=None):
        uah = self.env["res.currency"].with_context(active_test=False).search([("name", "=", "UAH")])
        uah.active = active
        uah.rate_ids.unlink()
        if rate:
            self.env["res.currency.rate"].create({
                "currency_id": uah.id, "rate": rate, "name": fields.Date.today(),
                "company_id": self.env.company.id})
        return uah

    def test_currency_warning_uah_inactive(self):
        self._uah(active=False)
        order = self._order()
        if order.currency_id.name == "UAH":
            self.skipTest("company currency is UAH")
        self.assertIn("not active", self.carrier._np_currency_warning(order))
        wiz = self._wizard(order=order)
        self._rate(wiz)
        self.assertIn("not active", wiz.delivery_message)

    def test_currency_warning_no_rate(self):
        self._uah(active=True, rate=None)
        order = self._order()
        if order.currency_id.name == "UAH":
            self.skipTest("company currency is UAH")
        self.assertIn("no exchange rate", self.carrier._np_currency_warning(order))

    def test_no_currency_warning_with_rate(self):
        self._uah(active=True, rate=40.0)
        order = self._order()
        if order.currency_id != self.env.company.currency_id:
            self.skipTest("order currency differs from company currency")
        self.assertFalse(self.carrier._np_currency_warning(order))
        wiz = self._wizard(order=order)
        self._rate(wiz)
        self.assertFalse(wiz.delivery_message)

    def test_no_currency_warning_for_uah_order(self):
        uah = self._uah(active=True, rate=1.0)
        order = self._order()
        order.pricelist_id = self.env["product.pricelist"].create({"name": "UAH", "currency_id": uah.id})
        self.assertFalse(self.carrier._np_currency_warning(order))

    def test_np_error_is_readable(self):
        from odoo.exceptions import UserError
        wiz = self._wizard()
        with patch(CALL, side_effect=UserError("Nova Poshta error: bad city")):
            result = wiz._get_delivery_rate()
        self.assertEqual(result["error_message"], "Nova Poshta error: bad city")
        self.assertEqual(wiz.display_price, 0.0)

    def test_missing_sender_city(self):
        self.carrier.np_sender_city_id = False
        wiz = self._wizard()
        with patch(CALL) as call:
            result = wiz._get_delivery_rate()
        self.assertTrue(result["error_message"])
        call.assert_not_called()

    def test_rate_from_order_without_wizard(self):
        order = self._order()
        order.write({"np_city_id": self.city.id, "np_total_weight": 2.0, "np_cod": True,
                     "np_cod_amount": 500, "np_delivery_kind": "address"})
        with patch(CALL, return_value=_price()) as call:
            res = self.carrier.rate_shipment(order)
        self.assertTrue(res["success"])
        self.assertEqual(res["price"], 110.10)
        self.assertEqual(call.call_args.args[3]["ServiceType"], "WarehouseDoors")
