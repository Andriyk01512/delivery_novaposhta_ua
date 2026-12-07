from odoo.exceptions import UserError, ValidationError
from odoo.tests import Form, tagged

from ..models.np_utils import PHONE_PREFIX, normalize_phone, phone_is_empty
from unittest.mock import patch

from .common import NpOrderCase
from .test_payers import PRICE
from .test_ttn import CALL, NpWaybillCase, _fake_np

EMPTY_MSG = "Enter the recipient's phone"
FORMAT_MSG = "Phone must have the format +380XXXXXXXXX (10 digits after +38)."


@tagged("post_install", "-at_install")
class TestNpPhone(NpOrderCase):
    """Only Ukrainian phones: +380 and 9 digits. The prefix '+38' is typed in advance."""

    def _form(self, order=None):
        return Form(self.env["choose.delivery.carrier"].with_context(
            default_order_id=(order or self._order()).id, default_carrier_id=self.carrier.id))

    def _wizard(self, phone, **vals):
        wiz = self.env["choose.delivery.carrier"].create({
            "order_id": self._order().id, "carrier_id": self.carrier.id,
            "np_delivery_kind": "warehouse", "np_city_id": self.city.id, "np_warehouse_id": self.branch.id,
            "np_recipient_last_name": "Шевченко", "np_recipient_first_name": "Тарас", **vals})
        if phone is not None:
            wiz._write({"np_recipient_phone": phone})   # as stored, without the checks of create/write
            wiz.invalidate_recordset(["np_recipient_phone"])
        return wiz

    # ---- the rule ----

    def test_accepted_formats(self):
        for raw in ("0670001234", "380670001234", "+380670001234", "+38 (067) 000-12-34", " 067 000 12 34 ",
                    "80670001234", "067 000 12 34", "(067) 000-12-34", "+38 067 000 12 34", "067-000-12-34",
                    "38 067 000 12 34", "+38(067)0001234"):
            self.assertEqual(normalize_phone(raw), "+380670001234", raw)

    def test_refused(self):
        for raw in ("067000123", "067000123455", "06700012340", "3806700012", "38067000123455",   # 9, 13, 11 digits
                    "abc0670001234", "067000123a5", "067-000-12-3x", "+0670001234", "+48670001234",
                    "+38+3809787", "0670001234+", "097.871.47.75", "097_871_47_75", "097/871/47/75", "", None,
                    "+38", "+38 "):
            self.assertIsNone(normalize_phone(raw), raw)

    def test_bare_prefix_is_empty(self):
        for raw in (None, False, "", " ", "+38", "+38 ", " + 38"):
            self.assertTrue(phone_is_empty(raw), raw)
        for raw in ("+380", "0670001234", "+380670001234", "abc"):
            self.assertFalse(phone_is_empty(raw), raw)

    # ---- the prefix in the window and in the contact ----

    def test_new_window_has_the_prefix(self):
        self.assertTrue(self.partner.phone)
        form = self._form()
        self.assertEqual(form.np_recipient_phone, PHONE_PREFIX)
        form.np_recipient_phone = "+380670001234"   # the manager types the 10 digits after +38
        self.assertEqual(form.np_recipient_phone, "+380670001234")

    def test_prefix_is_not_added_to_a_phone_that_is_there(self):
        # from the customer's list
        self.partner._np_remember_delivery(contact={
            "last_name": "Коваль", "first_name": "Ірина", "phone": "0501112233"})
        self.assertEqual(self._form().np_recipient_phone, "+380501112233")
        # from the order
        order = self._order()
        order.write({"carrier_id": self.carrier.id, "np_city_id": self.city.id,
                     "np_recipient_last_name": "Шевченко", "np_recipient_first_name": "Тарас",
                     "np_recipient_phone": "0671234567"})
        self.assertEqual(self._form(order).np_recipient_phone, "+380671234567")

    def test_other_carrier_has_no_prefix(self):
        form = Form(self.env["choose.delivery.carrier"].with_context(
            default_order_id=self._order().id, default_carrier_id=self.fixed_carrier.id))
        self.assertFalse(form.np_recipient_phone)

    def test_new_contact_row_has_the_prefix(self):
        self.assertEqual(self.env["np.partner.contact"].default_get(["phone"])["phone"], "+38")
        form = Form(self.env["np.partner.contact"].with_context(default_partner_id=self.partner.id))
        self.assertEqual(form.phone, "+38")

    # ---- no input limit, pasted numbers (19.0.1.59.0) ----

    def test_no_input_limit(self):
        """The 13-character limit (size + JS patch of the phone widget) is gone: a pasted number with spaces,
        brackets and hyphens reaches the server whole and is normalized there."""
        wizard = self.env["choose.delivery.carrier"].fields_get(["np_recipient_phone"])
        contact = self.env["np.partner.contact"].fields_get(["phone"])
        self.assertFalse(wizard["np_recipient_phone"].get("size"))
        self.assertFalse(contact["phone"].get("size"))
        bundle = self.env["ir.qweb"]._get_asset_bundle("web.assets_backend", js=True, css=False)
        self.assertFalse(any("phone_field_maxlength" in a.url for a in bundle.javascripts))
        views = self.env["choose.delivery.carrier"].get_views([(False, "form")])
        self.assertRegex(views["views"]["form"]["arch"], r'name="np_recipient_phone"[^>]*widget="phone"')

    def test_pasted_formats_after_the_prefix(self):
        for raw in ("+38+380670001234", "+38+38 (067) 000-12-34", "+38380670001234", "+3880670001234",
                    "+38 (067) 000-12-34", "+38 067 000 12 34", "(067) 000-12-34", "380670001234"):
            self.assertEqual(normalize_phone(raw), "+380670001234", raw)

    def test_pasted_number_in_the_window_is_normalized(self):
        for raw in ("+38 (067) 000-12-34", "+38+380670001234", " 067 000 12 34 ", "380670001234"):
            wiz = self.env["choose.delivery.carrier"].create({
                "order_id": self._order().id, "carrier_id": self.carrier.id, "np_recipient_phone": raw})
            self.assertEqual(wiz.np_recipient_phone, "+380670001234", raw)
        form = Form(self.env["choose.delivery.carrier"].with_context(
            default_order_id=self._order().id, default_carrier_id=self.carrier.id))
        form.np_recipient_phone = "+38 (067) 000-12-34"
        self.assertEqual(form.np_recipient_phone, "+380670001234")

    def test_wrong_phone_in_the_window_gives_a_warning(self):
        wiz = self.env["choose.delivery.carrier"].new({"np_recipient_phone": "+38 (067) 000-12"})
        result = wiz._onchange_np_recipient_phone()
        self.assertIn(FORMAT_MSG, result["warning"]["message"])
        self.assertEqual(wiz.np_recipient_phone, "+38 (067) 000-12")   # kept as typed, to be corrected
        wiz.np_recipient_phone = "+38"
        self.assertFalse(wiz._onchange_np_recipient_phone())   # the bare prefix is just empty

    def test_pasted_number_in_a_contact_row_is_normalized(self):
        contact = self.env["np.partner.contact"].create({
            "partner_id": self.partner.id, "last_name": "Коваль", "first_name": "Ірина",
            "phone": "+38 (067) 000-12-34"})
        self.assertEqual(contact.phone, "+380670001234")

    # ---- empty phone ----

    def test_bare_prefix_is_empty_in_the_window(self):
        wiz = self._wizard("+38")
        self.assertIn("Recipient phone", wiz._np_missing_fields())
        with self.assertRaises(UserError) as ctx:
            wiz.button_confirm()
        self.assertIn(EMPTY_MSG, ctx.exception.args[0])
        with self.assertRaises(UserError) as ctx:
            wiz.update_price()
        self.assertIn(EMPTY_MSG, ctx.exception.args[0])
        self.assertFalse(wiz.order_id.carrier_id)

    def test_bare_prefix_is_stored_empty_by_write(self):
        wiz = self.env["choose.delivery.carrier"].create({
            "order_id": self._order().id, "carrier_id": self.carrier.id, "np_recipient_phone": "+38"})
        self.assertFalse(wiz.np_recipient_phone)
        order = self._order()
        order.np_recipient_phone = "+38"
        self.assertFalse(order.np_recipient_phone)

    def test_empty_phone_of_the_order_is_missing(self):
        order = self._order()
        order.write({"np_delivery_kind": "warehouse", "np_city_id": self.city.id,
                     "np_warehouse_id": self.branch.id, "np_recipient_last_name": "Шевченко",
                     "np_recipient_first_name": "Тарас"})
        self.assertEqual(order._np_missing_fields(), ["Recipient phone"])

    # ---- wrong phone ----

    def test_wrong_phone_in_the_window_is_refused(self):
        for raw in ("+38067000123", "+38067000123a", "+38+3809787", "+3806700012"):
            wiz = self._wizard(raw)
            with self.assertRaises(UserError) as ctx:
                wiz.button_confirm()
            self.assertIn(FORMAT_MSG, ctx.exception.args[0], raw)
            with self.assertRaises(UserError):
                wiz.update_price()
            self.assertFalse(wiz.order_id.carrier_id, raw)

    def test_wrong_phone_is_refused_when_the_window_is_saved(self):
        # also the long ones: the column of the window (13 characters) must not cut them into a valid number
        for raw in ("067000123", "06700012345", "abc0670001234", "+38+3809787", "+3806700012345",
                    "+380670001234999"):
            with self.assertRaises(ValidationError, msg=raw):
                self.env["choose.delivery.carrier"].create({
                    "order_id": self._order().id, "carrier_id": self.carrier.id, "np_recipient_phone": raw})
        wiz = self.env["choose.delivery.carrier"].create({
            "order_id": self._order().id, "carrier_id": self.carrier.id, "np_recipient_phone": "0670001234"})
        with self.assertRaises(ValidationError):
            wiz.np_recipient_phone = "+3806700012345"
        self.assertEqual(wiz.np_recipient_phone, "+380670001234")

    def test_phone_formats_are_stored_normalized(self):
        for raw in ("0670001234", "380670001234", "+380670001234"):
            order = self._order()
            order.np_recipient_phone = raw
            self.assertEqual(order.np_recipient_phone, "+380670001234", raw)

    # ---- contacts ----

    def test_contact_phone_constraint(self):
        Contact = self.env["np.partner.contact"]
        base = {"partner_id": self.partner.id, "last_name": "Коваль", "first_name": "Ірина"}
        for raw in ("+38", "067000123", "06700012345", "abc0670001234", "+38+3809787", "+3806700012345"):
            with self.assertRaises(ValidationError, msg=raw) as ctx:
                Contact.create(dict(base, phone=raw))
            self.assertIn(FORMAT_MSG, ctx.exception.args[0])
        for raw in ("0670001234", "380670001234", "+380670001234"):
            self.assertEqual(Contact.create(dict(base, phone=raw)).phone, "+380670001234")

    def test_remember_skips_a_wrong_phone_but_saves_the_address(self):
        address = {"kind": "warehouse", "city_id": self.city.id, "warehouse_id": self.branch.id}
        for raw in ("+38", "067000123", "067000123a5", "+38+3809787"):
            result = self.partner._np_remember_delivery(
                contact={"last_name": "Коваль", "first_name": "Ірина", "phone": raw}, address=address)
            self.assertFalse(result["contact"], raw)
            self.assertTrue(result["address"], raw)
        self.assertFalse(self.partner.np_contact_ids)
        self.assertEqual(len(self.partner.np_address_ids), 1)   # found again, not repeated

    def test_confirming_with_the_bare_prefix_saves_nothing(self):
        wiz = self._wizard("+38")
        with self.assertRaises(UserError):
            wiz.button_confirm()
        self.assertFalse(self.partner.np_contact_ids or self.partner.np_address_ids)


@tagged("post_install", "-at_install")
class TestNpSenderPhoneFormat(NpWaybillCase):
    """A sender phone saved with formatting (before the check existed, or typed in the carrier) keeps rate and
    waybill working: every use normalizes it."""

    FORMATTED = ("+38 (050) 111-22-33", "050 111 22 33", "(050) 111-22-33", "38 050 111 22 33")

    def test_formatted_sender_phone_is_stored_normalized(self):
        for raw in self.FORMATTED:
            self.carrier.np_sender_phone = raw
            self.assertEqual(self.carrier.np_sender_phone, "+380501112233", raw)
        with self.assertRaises(ValidationError):
            self.carrier.np_sender_phone = "050 111 22 3x"

    def test_formatted_value_already_in_the_database_still_works(self):
        for raw in self.FORMATTED:
            self.carrier._write({"np_sender_phone": raw})   # a raw value: as an older database may hold it
            self.carrier.invalidate_recordset(["np_sender_phone"])
            self.assertEqual(self.carrier.np_sender_phone, raw)
            # rate
            order = self._confirmed_order()
            wiz = self.env["choose.delivery.carrier"].create({"order_id": order.id, "carrier_id": self.carrier.id})
            wiz.write({"np_recipient_phone": "0671234567"})
            with patch(CALL, return_value=PRICE):
                wiz.update_price()
            self.assertTrue(wiz.display_price or wiz.np_cost_delivery, raw)
            # waybill: the sender phone goes to NP as 380XXXXXXXXX
            picking = order.picking_ids
            with patch(CALL, side_effect=_fake_np()):
                self.assertEqual(self.carrier._np_document_props(
                    picking, order, "rcp-1", "rcp-contact-1")["SendersPhone"], "380501112233", raw)
                self._validate(picking)
            self.assertTrue(picking.np_ttn_number, raw)

    def test_other_writes_of_the_carrier_are_not_blocked_by_a_formatted_phone(self):
        self.carrier._write({"np_sender_phone": "+38 (050) 111-22-33"})
        self.carrier.invalidate_recordset(["np_sender_phone"])
        self.carrier.name = "Nova Poshta 2"   # the phone constraint runs only when the phone is written
        self.assertEqual(self.carrier.name, "Nova Poshta 2")
