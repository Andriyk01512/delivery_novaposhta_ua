"""'From' in the shipping window: another sender point than the one of the delivery method
(frontend step 1b). Branch or parcel locker only; the contact person and the phone stay those of the
delivery method. The API is mocked."""
import json
from unittest.mock import patch

from lxml import etree

from odoo.tests import Form, tagged

from .test_ttn import CALL, NpWaybillCase, _fake_np
from .test_update import NpWindowCase, _FakeNp

PRICE = [{"AssessedCost": 745, "Cost": "75.20", "CostRedelivery": "34.90", "CostPack": "0.00"}]


class NpSenderPointCase(NpWaybillCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        Warehouse = cls.env["np.warehouse"]
        cls.lviv = cls.env["np.city"].create({"ref": "city-lviv", "name": "Львів"})
        cls.lviv_locker = Warehouse.create({
            "ref": "pm-lviv", "name": "Поштомат №106", "city_id": cls.lviv.id, "kind": "postomat"})
        cls.lviv_branch = Warehouse.create({
            "ref": "wh-lviv", "name": "Відділення №3", "city_id": cls.lviv.id, "kind": "branch"})
        cls.carrier.np_sender_extra_point_ids = cls.lviv_locker | cls.lviv_branch
        cls._np_default_box(cls.box)

    def _form(self, order=None):
        form = Form(self.env["choose.delivery.carrier"].with_context(
            default_order_id=(order or self._order()).id, default_carrier_id=self.carrier.id))
        form.np_city_id = self.city
        form.np_warehouse_id = self.branch
        form.np_recipient_last_name = "Шевченко"
        form.np_recipient_first_name = "Тарас"
        form.np_recipient_phone = "0671234567"
        return form

    @staticmethod
    def _price_props(call):
        return [c.args[3] for c in call.call_args_list if c.args[2] == "getDocumentPrice"]


@tagged("post_install", "-at_install")
class TestNpSenderPointWindow(NpSenderPointCase):

    def test_default_point_and_saved_list(self):
        form = self._form()
        self.assertEqual(form.np_sender_warehouse_id, self.sender_branch)
        self.assertEqual(form.np_sender_city_id, self.sender_city)
        self.assertEqual(form.np_sender_kind, "branch")
        self.assertEqual(form.np_sender_saved_id, self.sender_branch)
        self.assertTrue(form.np_has_sender_points)
        self.assertEqual(set(form.np_sender_saved_ids.ids),
                         {self.sender_branch.id, self.lviv_locker.id, self.lviv_branch.id})

    def test_no_extra_points_no_saved_list(self):
        self.carrier.np_sender_extra_point_ids = False
        self.assertFalse(self._form().np_has_sender_points)

    def test_saved_point_fills_type_and_city(self):
        form = self._form()
        form.np_sender_saved_id = self.lviv_locker
        self.assertEqual(form.np_sender_warehouse_id, self.lviv_locker)
        self.assertEqual(form.np_sender_kind, "postomat")
        self.assertEqual(form.np_sender_city_id, self.lviv)
        self.assertTrue(form.np_from_postomat)
        self.assertIn("Поштомат №106", form.np_sender_note)

    def test_type_or_city_change_clears_the_point(self):
        form = self._form()
        form.np_sender_kind = "postomat"
        self.assertFalse(form.np_sender_warehouse_id)
        form.np_sender_kind = "branch"
        form.np_sender_warehouse_id = self.sender_branch
        form.np_sender_city_id = self.lviv
        self.assertFalse(form.np_sender_warehouse_id)
        form.np_sender_warehouse_id = self.lviv_branch
        self.assertEqual(form.np_sender_saved_id, self.lviv_branch)

    def test_rate_uses_the_city_of_the_point(self):
        form = self._form()
        form.np_sender_saved_id = self.lviv_branch
        wiz = form.save()
        with patch(CALL, return_value=PRICE) as call:
            wiz.update_price()
        self.assertEqual(self._price_props(call)[-1]["CitySender"], "city-lviv")

    def test_point_change_recalculates_a_shown_rate(self):
        wiz = self._form().save()
        with patch(CALL, return_value=PRICE) as call:
            wiz.update_price()
        self.assertEqual(self._price_props(call)[-1]["CitySender"], "city-s")
        form = Form(wiz)
        with patch(CALL, return_value=PRICE) as call:
            form.np_sender_saved_id = self.lviv_branch
        self.assertEqual(self._price_props(call)[-1]["CitySender"], "city-lviv")
        self.assertFalse(form.np_rate_stale)

    def test_order_keeps_only_another_point(self):
        order = self._order()
        with patch(CALL, return_value=PRICE):     # the window of an order with a carrier asks a rate
            form = self._form(order)
            form.np_sender_saved_id = self.lviv_branch
            wiz = form.save()
            wiz.update_price()
            wiz.button_confirm()
            self.assertEqual(order.np_sender_warehouse_id, self.lviv_branch)
            # the window opens with the point of the order
            self.assertEqual(self._form(order).np_sender_warehouse_id, self.lviv_branch)
            # back to the default point: nothing is stored, the setting of the delivery method counts
            form = self._form(order)
            form.np_sender_saved_id = self.sender_branch
            wiz = form.save()
            wiz.update_price()
            wiz.button_confirm()
        self.assertFalse(order.np_sender_warehouse_id)

    def test_without_a_point_the_waybill_needs_the_setting(self):
        # an empty 'From' is not stored on the order: the point of the delivery method counts, and the
        # waybill is refused without it (carrier._np_check_sender), as before 19.0.1.46.0
        wiz = self._form().save()
        wiz.np_sender_warehouse_id = False
        self.assertNotIn("Sender point", wiz._np_missing_fields())

    def test_saved_list_shows_the_city(self):
        name = self.lviv_locker.with_context(np_with_city=True).display_name
        self.assertEqual(name, "Львів, Поштомат №106")
        self.assertEqual(self.lviv_locker.display_name, "Поштомат №106")

    def test_view_from_block(self):
        arch = etree.fromstring(self.env["choose.delivery.carrier"].get_view(
            self.env.ref("delivery.choose_delivery_carrier_view_form").id)["arch"])
        origin = arch.xpath("//group[@name='np_origin']")[0]
        # 19.0.1.53.0: changed while the waybill can be changed; only the mode 'View only' locks them
        for name in ("np_sender_kind", "np_sender_city_id", "np_sender_warehouse_id", "np_sender_saved_id"):
            field = origin.xpath(".//field[@name='%s']" % name)[0]
            self.assertTrue(field.get("readonly").startswith("np_view_only"), name)
            self.assertNotIn("np_has_waybill", field.get("readonly"), name)
        kind = origin.xpath(".//field[@name='np_sender_kind']")[0]
        self.assertEqual(kind.get("widget"), "radio")
        # only branch and parcel locker: no 'address' for the sender
        self.assertEqual([k for k, _l in self.env["choose.delivery.carrier"]._fields["np_sender_kind"].selection],
                         ["branch", "postomat"])


@tagged("post_install", "-at_install")
class TestNpSenderPointWaybill(NpSenderPointCase):

    def _send(self, order):
        with patch(CALL, side_effect=_fake_np()) as call:
            self.carrier._np_send_one(order.picking_ids)
        return [c.args[3] for c in call.call_args_list if c.args[2] == "save"][-1]

    def test_waybill_from_the_chosen_point(self):
        order = self._confirmed_order()
        order.np_sender_warehouse_id = self.lviv_branch
        props = self._send(order)
        self.assertEqual(props["SenderAddress"], "wh-lviv")
        self.assertEqual(props["CitySender"], "city-lviv")
        self.assertEqual(props["Sender"], "snd-1")               # the sender of the delivery method
        self.assertEqual(props["ContactSender"], "snd-contact-1")

    def test_waybill_without_a_chosen_point(self):
        props = self._send(self._confirmed_order())
        self.assertEqual((props["SenderAddress"], props["CitySender"]), ("wh-s", "city-s"))

    def test_chosen_parcel_locker_applies_its_rules(self):
        order = self._confirmed_order()
        order.np_sender_warehouse_id = self.lviv_locker
        self.assertTrue(order._np_from_postomat())
        self.assertIn("Поштомат №106", order._np_from_postomat_note())
        order.np_declared_value = 20000
        self.assertTrue(any("sending from a parcel locker" in m for m in order._np_send_blockers()))

    def test_point_that_does_not_accept_parcels_blocks(self):
        order = self._confirmed_order()
        self.lviv_branch.only_receiving = True
        order.np_sender_warehouse_id = self.lviv_branch
        self.assertTrue(any("does not accept parcels" in m for m in order._np_send_blockers()))

    def test_point_of_the_other_mode_blocks(self):
        order = self._confirmed_order()
        self.lviv_branch.prod_environment = True
        order.np_sender_warehouse_id = self.lviv_branch
        self.assertTrue(any("other connection mode" in m for m in order._np_send_blockers()))


@tagged("post_install", "-at_install")
class TestNpSenderPointCreatedWaybill(NpWindowCase):

    def test_created_waybill_keeps_its_point(self):
        lviv = self.env["np.city"].create({"ref": "city-lviv", "name": "Львів"})
        other = self.env["np.warehouse"].create({"ref": "wh-lviv", "name": "Відділення №3", "city_id": lviv.id})
        self.order.np_sender_warehouse_id = other           # e.g. changed after the waybill
        wiz = self._window()
        self.assertTrue(wiz.np_has_waybill)
        self.assertEqual(wiz.np_sender_warehouse_id.ref, self.old["SenderAddress"])   # the waybill's point
        fake = _FakeNp(self.old)
        with patch(CALL, side_effect=fake):
            wiz.button_confirm()
        # 19.0.1.53.0: the order follows the point of the window (here the waybill's = the method's)
        self.assertEqual(self.order._np_sender_point().ref, self.old["SenderAddress"])
        sent = [c for c in fake.calls if c[1] == "update"]
        for call in sent:
            self.assertEqual(call[2]["SenderAddress"], self.old["SenderAddress"])
            self.assertEqual(call[2]["CitySender"], self.old["CitySender"])
        self.assertEqual(json.loads(self.picking.np_doc_payload)["SenderAddress"], self.old["SenderAddress"])
