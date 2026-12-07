import json
from datetime import timedelta
from unittest.mock import patch

from odoo import fields
from odoo.exceptions import UserError
from odoo.tests import Form, tagged

from .common import NpOrderCase
from .test_update import NpWindowCase, _FakeNp
from .test_ttn import CALL

CONTACT = {"last_name": "Коваль", "first_name": "Ірина", "middle_name": "Петрівна", "phone": "+380501112233"}


@tagged("post_install", "-at_install")
class TestNpWindowBook(NpOrderCase):
    """'From saved' in the 'Add shipping' window and saving to the customer's list (no waybill)."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.branch2 = cls.env["np.warehouse"].create({
            "ref": "wh-2", "name": "Відділення №2", "city_id": cls.city.id})
        cls.city2 = cls.env["np.city"].create({"ref": "city-2", "name": "Київ"})
        cls.khreshchatyk = cls.env["np.street"].create(
            {"ref": "st-x", "name": "Хрещатик", "street_type": "вул.", "city_id": cls.city2.id})

    def _form(self, order):
        return Form(self.env["choose.delivery.carrier"].with_context(
            default_order_id=order.id, default_carrier_id=self.carrier.id))

    def _save(self, partner, contact=None, address=None):
        return partner._np_remember_delivery(contact=contact, address=address)

    def _fill(self, form):
        form.np_city_id = self.city
        form.np_warehouse_id = self.branch
        form.np_recipient_last_name = "Шевченко"
        form.np_recipient_first_name = "Тарас"
        form.np_recipient_phone = "0671234567"

    # ---- opening ----

    def test_empty_customer_empty_fields(self):
        """No saved rows: rows hidden, name and phone empty although the partner has a phone and
        older orders have a recipient."""
        old = self._order()
        old.write({"np_recipient_last_name": "Бондаренко", "np_recipient_first_name": "Микола",
                   "np_recipient_phone": "+380660000077", "np_city_id": self.city.id})
        self.assertTrue(self.partner.phone)
        form = self._form(self._order())
        self.assertFalse(form.np_has_saved_contacts or form.np_has_saved_addresses)
        self.assertFalse(form.np_saved_contact_id or form.np_saved_address_id)
        for name in ("np_recipient_last_name", "np_recipient_first_name", "np_recipient_middle_name",
                     "np_city_id", "np_warehouse_id"):
            self.assertFalse(form[name], name)
        self.assertEqual(form.np_recipient_phone, "+38")   # only the prefix, never the partner's phone
        self.assertEqual(form.np_delivery_kind, "warehouse")

    def test_top_rows_are_filled_in(self):
        self._save(self.partner, CONTACT, {"kind": "warehouse", "city_id": self.city.id,
                                           "warehouse_id": self.branch.id})
        top = self._save(self.partner, dict(CONTACT, last_name="Мельник"),
                         {"kind": "address", "city_id": self.city2.id, "street_id": self.khreshchatyk.id,
                          "house": "1", "flat": "2", "note": "домофон 5"})
        form = self._form(self._order())
        self.assertTrue(form.np_has_saved_contacts and form.np_has_saved_addresses)
        self.assertEqual(form.np_saved_contact_id, top["contact"])
        self.assertEqual(form.np_saved_address_id, top["address"])
        self.assertEqual((form.np_recipient_last_name, form.np_recipient_first_name,
                          form.np_recipient_middle_name, form.np_recipient_phone),
                         ("Мельник", "Ірина", "Петрівна", "+380501112233"))
        self.assertEqual((form.np_delivery_kind, form.np_city_id, form.np_street_id, form.np_house, form.np_flat,
                          form.np_address_note), ("address", self.city2, self.khreshchatyk, "1", "2", "домофон 5"))
        self.assertFalse(form.np_warehouse_id)

    def test_choose_another_row(self):
        older = self._save(self.partner, CONTACT, {"kind": "warehouse", "city_id": self.city.id,
                                                   "warehouse_id": self.branch2.id})
        self._save(self.partner, dict(CONTACT, last_name="Мельник", phone="+380671112233"),
                   {"kind": "address", "city_id": self.city2.id, "street_id": self.khreshchatyk.id, "house": "1"})
        form = self._form(self._order())
        form.np_saved_address_id = older["address"]
        form.np_saved_contact_id = older["contact"]
        self.assertEqual((form.np_delivery_kind, form.np_city_id, form.np_warehouse_id),
                         ("warehouse", self.city, self.branch2))
        self.assertFalse(form.np_street_id or form.np_house or form.np_address_note)
        self.assertEqual((form.np_recipient_last_name, form.np_recipient_phone), ("Коваль", "+380501112233"))
        # still editable by hand
        form.np_recipient_first_name = "Олена"
        self.assertEqual(form.np_recipient_first_name, "Олена")

    def test_rows_of_other_mode_and_other_partner_not_offered(self):
        prod_city = self.env["np.city"].create({"ref": "c-p", "name": "Одеса", "prod_environment": True})
        prod_wh = self.env["np.warehouse"].create({
            "ref": "w-p", "name": "Відділення №7", "city_id": prod_city.id, "prod_environment": True})
        self._save(self.partner, CONTACT, {"kind": "warehouse", "city_id": prod_city.id,
                                           "warehouse_id": prod_wh.id})
        other = self.env["res.partner"].create({"name": "Other"})
        self._save(other, address={"kind": "warehouse", "city_id": self.city.id,
                                   "warehouse_id": self.branch.id})
        form = self._form(self._order())   # test mode carrier
        self.assertFalse(form.np_has_saved_addresses)
        self.assertFalse(form.np_city_id)
        self.assertTrue(form.np_has_saved_contacts)   # contacts have no mode
        self.assertEqual(form.np_recipient_last_name, "Коваль")

    def test_delivery_address_partner_is_used(self):
        """The list of partner_shipping_id is offered and filled, not the one of the customer."""
        ship = self.env["res.partner"].create({"name": "Склад", "parent_id": self.partner.id, "type": "delivery"})
        self._save(self.partner, dict(CONTACT, last_name="Замовник"))
        self._save(ship, CONTACT, {"kind": "warehouse", "city_id": self.city.id, "warehouse_id": self.branch.id})
        order = self._order()
        order.partner_shipping_id = ship
        form = self._form(order)
        self.assertEqual(form.np_recipient_last_name, "Коваль")
        form.np_recipient_last_name = "Новий"
        form.save().button_confirm()
        self.assertEqual(ship.np_contact_ids[0].last_name, "Новий")
        self.assertEqual(len(self.partner.np_contact_ids), 1)

    # ---- confirming ----

    def test_add_saves_new_rows_on_top(self):
        self._save(self.partner, CONTACT, {"kind": "warehouse", "city_id": self.city.id,
                                           "warehouse_id": self.branch.id})
        order = self._order()
        form = self._form(order)
        form.np_warehouse_id = self.branch2
        form.np_recipient_last_name = "Мельник"
        form.save().button_confirm()
        self.assertEqual(order.carrier_id, self.carrier)
        self.assertEqual(len(self.partner.np_contact_ids), 2)
        self.assertEqual(self.partner.np_contact_ids[0].last_name, "Мельник")
        self.assertEqual(self.partner.np_address_ids[0].warehouse_id, self.branch2)

    def test_add_same_rows_changes_nothing(self):
        first = self._save(self.partner, CONTACT, {"kind": "warehouse", "city_id": self.city.id,
                                                   "warehouse_id": self.branch.id})
        self._save(self.partner, dict(CONTACT, last_name="Мельник"),
                   {"kind": "warehouse", "city_id": self.city.id, "warehouse_id": self.branch2.id})
        def rows():
            return [(r.id, r.sequence) for r in (*self.partner.np_contact_ids, *self.partner.np_address_ids)]
        before = rows()
        form = self._form(self._order())
        form.np_saved_contact_id = first["contact"]
        form.np_saved_address_id = first["address"]
        form.save().button_confirm()
        self.assertEqual(rows(), before)

    def test_empty_customer_saved_after_add(self):
        order = self._order()
        form = self._form(order)
        self._fill(form)
        form.save().button_confirm()
        self.assertEqual(self.partner.np_contact_ids.mapped("phone"), ["+380671234567"])
        self.assertEqual(self.partner.np_address_ids.warehouse_id, self.branch)
        # the next order gets them
        form = self._form(self._order())
        self.assertEqual((form.np_recipient_last_name, form.np_warehouse_id), ("Шевченко", self.branch))

    def test_reopening_shows_the_order(self):
        self._save(self.partner, CONTACT, {"kind": "warehouse", "city_id": self.city.id,
                                           "warehouse_id": self.branch2.id})
        order = self._order()
        order.write({"carrier_id": self.carrier.id, "np_delivery_kind": "warehouse",
                     "np_city_id": self.city.id, "np_warehouse_id": self.branch.id,
                     "np_recipient_last_name": "Шевченко", "np_recipient_first_name": "Тарас",
                     "np_recipient_phone": "+380671234567"})
        form = self._form(order)
        self.assertEqual((form.np_recipient_last_name, form.np_warehouse_id), ("Шевченко", self.branch))
        self.assertFalse(form.np_saved_contact_id or form.np_saved_address_id)   # not in the list
        self.assertTrue(form.np_has_saved_contacts)

    def test_reopening_marks_equal_row_without_rewriting(self):
        saved = self._save(self.partner, CONTACT)
        order = self._order()
        order.write({"carrier_id": self.carrier.id, "np_delivery_kind": "warehouse",
                     "np_city_id": self.city.id, "np_warehouse_id": self.branch.id,
                     "np_recipient_last_name": "КОВАЛЬ", "np_recipient_first_name": "Ірина",
                     "np_recipient_middle_name": "Петрівна", "np_recipient_phone": "+380501112233"})
        form = self._form(order)
        self.assertEqual(form.np_saved_contact_id, saved["contact"])
        self.assertEqual(form.np_recipient_last_name, "КОВАЛЬ")   # the order's text stays

    def test_duplicate_order_takes_the_list(self):
        self._save(self.partner, CONTACT, {"kind": "warehouse", "city_id": self.city.id,
                                           "warehouse_id": self.branch2.id})
        order = self._order()
        order.write({"carrier_id": self.carrier.id, "np_delivery_kind": "warehouse",
                     "np_city_id": self.city.id, "np_warehouse_id": self.branch.id,
                     "np_recipient_last_name": "Бондаренко", "np_recipient_first_name": "Микола",
                     "np_recipient_phone": "+380660000077"})
        form = self._form(order.copy())
        self.assertEqual((form.np_recipient_last_name, form.np_warehouse_id), ("Коваль", self.branch2))

    def test_get_rate_saves_nothing(self):
        from .test_payers import PRICE
        self.carrier.np_sender_city_id = self.city
        form = self._form(self._order())
        self._fill(form)
        wiz = form.save()
        with patch(CALL, return_value=PRICE):
            wiz.update_price()
        self.assertFalse(self.partner.np_contact_ids or self.partner.np_address_ids)

    def test_error_before_sending_saves_nothing(self):
        wiz = self.env["choose.delivery.carrier"].create(
            {"order_id": self._order().id, "carrier_id": self.carrier.id})
        wiz.np_recipient_last_name = "Мельник"
        with self.assertRaises(UserError):
            wiz.button_confirm()   # required fields missing
        self.assertFalse(self.partner.np_contact_ids)

    def test_saving_error_does_not_break_confirm(self):
        order = self._order()
        form = self._form(order)
        self._fill(form)
        wiz = form.save()
        Partner = type(self.env["res.partner"])
        with patch.object(Partner, "_np_remember_delivery", side_effect=UserError("boom")), \
                self.assertLogs("odoo.addons.delivery_novaposhta_ua.models.choose_delivery_carrier",
                                level="WARNING"):
            wiz.button_confirm()
        self.assertEqual(order.carrier_id, self.carrier)
        self.assertEqual(order.np_recipient_last_name, "Шевченко")

    def test_other_carrier_saves_nothing(self):
        order = self._order()
        form = Form(self.env["choose.delivery.carrier"].with_context(
            default_order_id=order.id, default_carrier_id=self.fixed_carrier.id))
        form.save().button_confirm()
        self.assertFalse(self.partner.np_contact_ids or self.partner.np_address_ids)

    def test_salesman_without_contact_creation(self):
        salesman = self.env["res.users"].create({
            "name": "NP salesman", "login": "np_salesman_window",
            "group_ids": [(6, 0, [self.env.ref("sales_team.group_sale_salesman").id,
                                  self.env.ref("stock.group_stock_user").id])]})
        self.assertFalse(salesman.has_group("base.group_partner_manager"))
        order = self._order()
        order.user_id = salesman
        env = self.env(user=salesman)
        form = Form(env["choose.delivery.carrier"].with_context(
            default_order_id=order.id, default_carrier_id=self.carrier.id))
        self._fill(form)
        form.save().button_confirm()
        self.assertEqual(self.partner.np_contact_ids.last_name, "Шевченко")
        self.assertEqual(self.partner.np_address_ids.warehouse_id, self.branch)


@tagged("post_install", "-at_install")
class TestNpWindowBookWaybill(NpWindowCase):
    """The order has a waybill: the list is saved only when Nova Poshta accepted the change
    (or nothing differs), never for a waybill that cannot be changed."""

    def _book(self):
        partner = self.order.partner_shipping_id
        return partner.np_contact_ids.ids + partner.np_address_ids.ids

    def test_update_accepted_saves(self):
        _w, result, fake = self._update(np_recipient_phone="0991112233")
        self.assertIn("update", fake.methods())
        self.assertEqual(result["params"]["type"], "success")
        self.assertEqual(self.order.partner_shipping_id.np_contact_ids[0].phone, "+380991112233")
        self.assertTrue(self.order.partner_shipping_id.np_address_ids)

    def test_same_values_saves(self):
        wiz = self._window()
        self.assertEqual(wiz.np_waybill_status, "same")
        with patch(CALL, side_effect=_FakeNp(self.old)):
            wiz.button_confirm()
        self.assertEqual(len(self.order.partner_shipping_id.np_contact_ids), 1)

    def test_refusal_saves_nothing(self):
        refuse = UserError("Nova Poshta error (InternetDocument.update): Weight is invalid")
        wiz, result, _f = self._update(_FakeNp(self.old, update=refuse), np_recipient_phone="0991112233")
        self.assertTrue(self._reopened(wiz, result))
        self.assertFalse(self._book())

    def test_unclear_answer_saves_nothing(self):
        from ..models.np_api_client import NpNetworkError
        fake = _FakeNp(self.old, update=NpNetworkError("timeout"), status=UserError("down"))
        wiz, result, _f = self._update(fake, np_recipient_phone="0991112233")
        self.assertTrue(self._reopened(wiz, result))
        self.assertFalse(self._book())

    def test_error_before_sending_saves_nothing(self):
        with self.assertRaises(UserError):
            # an empty description is built again from the goods now: a send date too far is the error
            far = fields.Date.context_today(self.env.user) + timedelta(days=30)
            self._update(np_doc_send_date=far, np_recipient_phone="0991112233")
        self.assertFalse(self._book())

    def _press_view_only(self):
        """Mode 'View only': nothing can be typed, 'Update' refuses and writes nothing."""
        wiz = self._window()
        self.assertTrue(wiz.np_view_only)
        fake = _FakeNp(self.old)
        with patch(CALL, side_effect=fake), self.assertRaises(UserError):
            wiz.button_confirm()
        self.assertEqual(fake.methods(), [])

    def test_locked_waybill_saves_nothing(self):
        self.carrier.np_allow_edit = False
        phone = self.order.np_recipient_phone
        self._press_view_only()
        self.assertEqual(self.order.np_recipient_phone, phone)   # the order is not written either
        self.assertFalse(self._book())

    def test_printed_label_saves_nothing(self):
        prefix = "%s-%s-" % (self.carrier._get_delivery_label_prefix(), self.picking.np_ttn_number)
        self.env["ir.attachment"].create({
            "name": prefix + "pdf_100x100.pdf", "raw": b"%PDF", "res_model": "stock.picking",
            "res_id": self.picking.id})
        self._press_view_only()
        self.assertFalse(self._book())

    def test_get_rate_saves_nothing(self):
        wiz = self._window(np_recipient_phone="0991112233")
        with patch(CALL, side_effect=_FakeNp(self.old)):
            wiz.update_price()
        self.assertFalse(self._book())
        self.assertTrue(json.loads(self.picking.np_doc_payload))
