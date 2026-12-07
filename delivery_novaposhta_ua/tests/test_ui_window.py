"""The 'Add shipping method' / 'Update shipping cost' window: layout (frontend step 1a), the flag
'The rate is out of date' and the hint 'declared value below cash on delivery'."""
from unittest.mock import patch

from lxml import etree

from odoo.exceptions import UserError
from odoo.tests import Form, tagged

from .test_ttn import CALL, NpWaybillCase

PRICE = [{"AssessedCost": 745, "Cost": "75.20", "CostRedelivery": "34.90", "CostPack": "0.00"}]


@tagged("post_install", "-at_install")
class TestNpWindowLayout(NpWaybillCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        arch = cls.env["choose.delivery.carrier"].get_view(
            cls.env.ref("delivery.choose_delivery_carrier_view_form").id)["arch"]
        cls.arch = etree.fromstring(arch)
        cls.block = cls.arch.xpath("//div[@name='np_block']")[0]

    def test_rows_and_groups(self):
        names = [g.get("name") for g in self.block.iter("group") if g.get("name")]
        for name in ("np_route", "np_origin", "np_destination", "np_people", "np_recipient", "np_parcel",
                     "np_payment", "np_cost", "np_seat"):
            self.assertIn(name, names)
        self.assertNotIn("np_waybill_doc", names)     # description and date are in 'Parcel' now
        # order of the rows: From | To, Recipient | Parcel, then the money row
        self.assertLess(names.index("np_origin"), names.index("np_destination"))
        self.assertLess(names.index("np_destination"), names.index("np_recipient"))
        self.assertLess(names.index("np_recipient"), names.index("np_parcel"))
        self.assertLess(names.index("np_parcel"), names.index("np_payment"))
        parcel = self.block.xpath(".//group[@name='np_parcel']")[0]
        for field in ("np_cargo_type", "np_declared_value", "np_doc_description", "np_doc_send_date"):
            self.assertTrue(parcel.xpath(".//field[@name='%s']" % field), field)
        payment = self.block.xpath(".//group[@name='np_payment']")[0]
        for field in ("np_payer_type", "np_doc_payment_method", "np_cod", "np_cod_amount",
                      "np_backward_payer_type"):
            self.assertTrue(payment.xpath(".//field[@name='%s']" % field), field)

    def test_get_rate_button_in_cost(self):
        cost = self.block.xpath(".//group[@name='np_cost']")[0]
        self.assertTrue(cost.xpath(".//button[@name='update_price']"))
        self.assertTrue(cost.xpath(".//field[@name='display_price']"))
        # the price row and the messages of the core are hidden for Nova Poshta
        for node in (self.arch.xpath("//label[@for='display_price']")[0],
                     self.arch.xpath("//button[@name='update_price']/..")[0]):
            if node.xpath("ancestor::div[@name='np_block']"):
                continue
            self.assertIn("delivery_type == 'novaposhta'", node.get("invisible"))
        core = [f.getparent() for f in self.arch.xpath(
            "//field[@name='invoicing_message' or @name='delivery_message']")
            if not f.xpath("ancestor::div[@name='np_block']")]
        self.assertEqual(len(core), 3)
        for node in core:
            self.assertIn("delivery_type == 'novaposhta'", node.get("invisible"))

    def test_all_conditional_messages_in_hints(self):
        allowed_outside = {"np_rate_stale", "np_book_hint", "np_book_empty_hint"}
        top = {"np_update_error", "np_waybill_status_text"}
        hints = self.block.xpath(".//div[@name='np_hints']")[0]
        self.assertTrue(hints.getparent().xpath("./group[@name='np_payment']"))   # under 'Payment'
        for alert in self.block.xpath(".//div[contains(@class, 'alert')][@invisible]"):
            if alert.xpath("ancestor::div[@name='np_hints']"):
                continue
            fields = {f.get("name") for f in alert.xpath(".//field")}
            self.assertTrue(alert.get("name") in allowed_outside or fields & top,
                            etree.tostring(alert)[:200])
        for name in ("np_sender_note", "np_cod_hint", "np_declared_cod_warning", "np_pack_ok",
                     "np_seats_locked_hint", "np_fit_warning"):
            self.assertTrue(hints.xpath(".//div[@name='%s']" % name), name)
        sender = hints.xpath(".//div[@name='np_sender_note']")[0]
        self.assertIn("alert-warning", sender.get("class"))   # always shown (19.0.1.58.0)
        declared = hints.xpath(".//div[@name='np_declared_cod_warning']")[0]
        self.assertIn("alert-danger", declared.get("class"))

    def test_branch_or_parcel_locker_label(self):
        labels = {l.get("string"): l.get("invisible") for l in self.block.xpath(
            ".//group[@name='np_destination']//label[@for='np_warehouse_id']")}
        self.assertEqual(labels, {
            "Branch": "np_delivery_kind in ('postomat', 'address')",
            "Parcel locker": "np_delivery_kind != 'postomat'",
        })
        labels = {l.get("string"): l.get("invisible") for l in self.block.xpath(
            ".//group[@name='np_origin']//label[@for='np_sender_warehouse_id']")}
        self.assertEqual(labels, {
            "Branch": "np_sender_kind == 'postomat'",
            "Parcel locker": "np_sender_kind != 'postomat'",
        })


@tagged("post_install", "-at_install")
class TestNpWindowRateStale(NpWaybillCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._np_default_box(cls.box)

    def _wizard(self, cod=True):
        form = Form(self.env["choose.delivery.carrier"].with_context(
            default_order_id=self._order().id, default_carrier_id=self.carrier.id))
        form.np_city_id = self.city
        form.np_warehouse_id = self.branch
        form.np_recipient_last_name = "Шевченко"
        form.np_recipient_first_name = "Тарас"
        form.np_recipient_phone = "0671234567"
        form.np_cod = cod
        form.np_payer_type = "Sender"
        form.np_backward_payer_type = "Recipient"
        return form.save()

    def _rated(self):
        wiz = self._wizard()
        with patch(CALL, return_value=PRICE):
            self.assertFalse(wiz._get_delivery_rate().get("error_message"))
        self.assertFalse(wiz.np_rate_stale)
        self.assertTrue(wiz.display_price)
        return wiz

    def test_sender_point_of_the_carrier(self):
        wiz = self._wizard()
        self.assertEqual(wiz.np_sender_warehouse_id, self.carrier.np_sender_warehouse_id)
        self.assertEqual(wiz.np_sender_city_id, self.carrier.np_sender_warehouse_id.city_id)
        self.assertEqual(wiz.np_sender_kind, "branch")

    def test_no_rate_yet_nothing_is_stale(self):
        form = Form(self._wizard())
        with patch(CALL, side_effect=UserError("NP is down")) as call:
            form.np_payer_type = "Recipient"
        self.assertFalse(form.np_rate_stale)
        self.assertFalse(call.called)

    def test_successful_recalculation_keeps_it_fresh(self):
        form = Form(self._rated())
        with patch(CALL, return_value=PRICE) as call:
            form.np_payer_type = "Recipient"
        self.assertTrue(call.called)
        self.assertFalse(form.np_rate_stale)

    def test_failed_recalculation_then_get_rate(self):
        wiz = self._rated()
        form = Form(wiz)
        with patch(CALL, side_effect=UserError("NP is down")):
            form.np_backward_payer_type = "Sender"
        self.assertTrue(form.np_rate_stale)
        form.save()
        self.assertTrue(wiz.np_rate_stale)
        with patch(CALL, return_value=PRICE):
            wiz.update_price()                   # 'Get rate'
        self.assertFalse(wiz.np_rate_stale)
        self.assertTrue(wiz.display_price)

    def test_recalculation_impossible_without_city(self):
        form = Form(self._rated())
        with patch(CALL, return_value=PRICE) as call:
            form.np_city_id = self.env["np.city"]
        self.assertFalse(call.called)
        self.assertTrue(form.np_rate_stale)


@tagged("post_install", "-at_install")
class TestNpWindowDeclaredCod(NpWaybillCase):

    def _wizard(self, declared, cod_amount):
        form = Form(self.env["choose.delivery.carrier"].with_context(
            default_order_id=self._order().id, default_carrier_id=self.carrier.id))
        form.np_cod = True
        form.np_cod_amount = cod_amount
        form.np_declared_value = declared
        return form

    def test_declared_below_cod(self):
        form = self._wizard(500, 1000)
        self.assertIn("less than the cash on delivery", form.np_declared_cod_warning)
        self.assertIn("will refuse", form.np_declared_cod_warning)

    def test_declared_enough_or_no_cod(self):
        form = self._wizard(1000, 1000)
        self.assertFalse(form.np_declared_cod_warning)
        form.np_declared_value = 500
        form.np_cod = False
        self.assertFalse(form.np_declared_cod_warning)
