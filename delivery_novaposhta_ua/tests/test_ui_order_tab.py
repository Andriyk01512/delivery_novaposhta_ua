"""Tab 'Nova Poshta' of the sales order (frontend step 3): read only, From | To, Recipient | Parcel,
Payment + Hints | Cost, the block 'Waybill' once it is created. The API is mocked."""
from unittest.mock import patch

from lxml import etree

from odoo.tests import Form, tagged

from .test_sender_point import NpSenderPointCase
from .test_ttn import CALL, _fake_np

PRICE = [{"AssessedCost": 745, "Cost": "75.20", "CostRedelivery": "34.90", "CostPack": "0.00"}]


@tagged("post_install", "-at_install")
class TestNpOrderTab(NpSenderPointCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        arch = cls.env["sale.order"].get_view(cls.env.ref("sale.view_order_form").id)["arch"]
        cls.page = etree.fromstring(arch).xpath("//page[@name='novaposhta']")[0]

    def test_layout(self):
        names = [g.get("name") for g in self.page.iter("group") if g.get("name")]
        for name in ("np_waybill", "np_origin", "np_destination", "np_recipient", "np_parcel",
                     "np_payment", "np_cost"):
            self.assertIn(name, names)
        self.assertLess(names.index("np_origin"), names.index("np_destination"))
        self.assertLess(names.index("np_recipient"), names.index("np_parcel"))
        hints = self.page.xpath(".//div[@name='np_hints']")[0]
        self.assertTrue(hints.getparent().xpath("./group[@name='np_payment']"))
        for alert in self.page.xpath(".//div[contains(@class, 'alert')]"):
            self.assertTrue(alert.xpath("ancestor::div[@name='np_hints']"), etree.tostring(alert)[:120])
        self.assertFalse(self.page.xpath(".//button"))       # no buttons on the tab

    def test_read_only_everywhere(self):
        Order = self.env["sale.order"]
        for field in self.page.xpath(".//field[not(ancestor::list)]"):
            name = field.get("name")
            if field.get("invisible") == "1":
                continue
            fdef = Order._fields[name]
            self.assertTrue(field.get("readonly") == "1" or fdef.readonly, name)

    def test_labels_without_np_and_recipient(self):
        strings = {f.get("name"): f.get("string") for f in self.page.iter("field") if f.get("string")}
        self.assertEqual(strings["np_delivery_kind"], "Delivery type")
        self.assertEqual(strings["np_city_id"], "City")
        self.assertEqual(strings["np_recipient_last_name"], "Last name")
        self.assertEqual(strings["np_recipient_first_name"], "First name")
        self.assertEqual(strings["np_recipient_middle_name"], "Middle name")
        self.assertEqual(strings["np_recipient_phone"], "Phone")
        labels = {l.get("string"): l.get("invisible") for l in self.page.xpath(
            ".//group[@name='np_destination']//label[@for='np_warehouse_id']")}
        self.assertEqual(labels, {"Branch": "np_delivery_kind in ('postomat', 'address')",
                                  "Parcel locker": "np_delivery_kind != 'postomat'"})

    def test_dimensions_and_weight_in_one_line(self):
        parcel = self.page.xpath(".//group[@name='np_parcel']")[0]
        dims = parcel.xpath(".//div[@name='np_dims']")[0]
        self.assertEqual([f.get("name") for f in dims.iter("field")],
                         ["np_length_cm", "np_width_cm", "np_height_cm", "np_volume"])
        for name in ("np_goods_weight", "np_box_weight"):
            self.assertFalse(parcel.xpath(".//field[@name='%s']" % name), name)
        order = self._order()
        order.write({"np_goods_weight": 0.5, "np_box_weight": 0.05, "np_total_weight": 0.55})
        self.assertEqual(order.np_weight_note, "goods 0.50 + box 0.05")
        order.np_box_weight = 0
        self.assertFalse(order.np_weight_note)

    def test_sender_point_shown(self):
        order = self._order()
        order.carrier_id = self.carrier
        self.assertEqual(order.np_sender_point_id, self.sender_branch)    # of the delivery method
        self.assertFalse(order.np_sender_note)
        order.np_sender_warehouse_id = self.lviv_locker                 # chosen in the window
        self.assertEqual(order.np_sender_point_id, self.lviv_locker)
        self.assertEqual(order.np_sender_point_kind, "postomat")
        self.assertEqual(order.np_sender_point_city_id, self.lviv)
        self.assertIn("Поштомат №106", order.np_sender_note)

    def test_sender_point_of_the_waybill(self):
        order = self._confirmed_order()
        picking = order.picking_ids
        with patch(CALL, side_effect=_fake_np()):
            self._validate(picking)
        self.assertTrue(order.np_ttn_number)
        order.np_sender_warehouse_id = self.lviv_branch                 # changed after the waybill
        self.assertEqual(order.np_sender_point_id, self.sender_branch)  # the point of the waybill

    def test_cost_saved_by_the_window(self):
        order = self._order()
        form = self._form(order)
        form.np_payer_type = "Sender"
        wiz = form.save()
        with patch(CALL, return_value=PRICE):
            wiz.update_price()
            wiz.button_confirm()
        self.assertEqual(order.np_cost_delivery, 75.20)
        self.assertAlmostEqual(order.np_delivery_amount,
                               sum(order.order_line.filtered("is_delivery").mapped("price_subtotal")))
        self.assertTrue(order.np_delivery_amount)

    def test_waybill_hints(self):
        hints = self.page.xpath(".//div[@name='np_hints']")[0]
        no_waybill = hints.xpath(".//div[@name='np_no_waybill_hint']")[0]
        self.assertEqual(no_waybill.get("invisible"), "not np_show_hints or np_ttn_number")
        created = hints.xpath(".//div[@name='np_waybill_created_hint']")[0]
        self.assertEqual(created.get("invisible"), "not np_show_hints or not np_ttn_number or not np_can_edit_waybill")
        self.assertTrue(created.xpath(".//field[@name='np_picking_id']"))
        waybill = self.page.xpath(".//group[@name='np_waybill']")[0]
        self.assertEqual(waybill.get("invisible"), "not np_ttn_number")
        copy = waybill.xpath(".//field[@name='np_ttn_number']")[0]
        self.assertEqual(copy.get("widget"), "CopyClipboardChar")
        self.assertTrue(waybill.xpath(".//group[@name='np_waybill_right']/field[@name='np_picking_id']"))
