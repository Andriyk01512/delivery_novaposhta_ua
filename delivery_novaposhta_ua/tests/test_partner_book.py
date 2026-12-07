from unittest.mock import patch

from lxml import etree

from odoo.exceptions import AccessError, ValidationError
from odoo.service.model import call_kw
from odoo.tests import Form, tagged

from ..models import np_utils
from .common import NpOrderCase


@tagged("post_install", "-at_install")
class TestNpPartnerBook(NpOrderCase):
    """Saved recipients and addresses of a customer, and the 'find or save' method."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.branch2 = cls.env["np.warehouse"].create({
            "ref": "wh-2", "name": "Відділення №2", "city_id": cls.city.id})
        cls.postomat = cls.env["np.warehouse"].create({
            "ref": "wh-pm", "name": "Поштомат №3", "city_id": cls.city.id})
        cls.city2 = cls.env["np.city"].create({"ref": "city-2", "name": "Київ"})
        cls.branch_kyiv = cls.env["np.warehouse"].create({
            "ref": "wh-k1", "name": "Відділення №1", "city_id": cls.city2.id})
        cls.contact = {"last_name": "Коваль", "first_name": "Ірина", "middle_name": "Петрівна",
                       "phone": "+380501112233"}
        cls.warehouse_addr = {"kind": "warehouse", "city_id": cls.city.id, "warehouse_id": cls.branch.id}
        Street = cls.env["np.street"]
        cls.st_gor = Street.create({"ref": "st-g", "name": "Городоцька", "street_type": "вул.",
                                    "city_id": cls.city.id})
        cls.st_zel = Street.create({"ref": "st-z", "name": "Зелена", "street_type": "вул.", "city_id": cls.city.id})
        cls.st_kyiv = Street.create({"ref": "st-k", "name": "Городоцька", "street_type": "вул.",
                                     "city_id": cls.city2.id})
        cls.street_addr = {"kind": "address", "city_id": cls.city.id, "street_id": cls.st_gor.id,
                           "house": "1", "flat": "5"}

    def _remember(self, contact=None, address=None, partner=None):
        return (partner or self.partner)._np_remember_delivery(contact=contact, address=address)

    def _order_of(self, partner):
        return partner.np_contact_ids.mapped("last_name")

    # ---- contacts ----

    def test_new_contact_goes_on_top(self):
        first = self._remember(self.contact)["contact"]
        second = self._remember(dict(self.contact, last_name="Мельник"))["contact"]
        self.assertEqual(self.partner.np_contact_ids, second | first)
        self.assertEqual(self.partner.np_contact_ids[0], second)

    def test_existing_contact_changes_nothing(self):
        first = self._remember(self.contact)["contact"]
        second = self._remember(dict(self.contact, last_name="Мельник"))["contact"]
        before = {r.id: r.sequence for r in self.partner.np_contact_ids}
        found = self._remember(self.contact)["contact"]   # the older one, now second in the list
        self.assertEqual(found, first)
        self.assertEqual(len(self.partner.np_contact_ids), 2)
        self.assertEqual({r.id: r.sequence for r in self.partner.np_contact_ids}, before)
        self.assertEqual(self.partner.np_contact_ids[0], second)

    def test_contact_differs_by_phone_or_middle_name(self):
        self._remember(self.contact)
        self._remember(dict(self.contact, phone="+380509998877"))
        self._remember(dict(self.contact, middle_name="Іванівна"))
        self._remember(dict(self.contact, middle_name=""))
        self.assertEqual(len(self.partner.np_contact_ids), 4)

    def test_contact_spaces_case_and_phone_format_are_the_same(self):
        first = self._remember(self.contact)["contact"]
        found = self._remember({"last_name": "  КОВАЛЬ ", "first_name": "ірина",
                                "middle_name": "петрівна  ", "phone": "050 111 22 33"})["contact"]
        self.assertEqual(found, first)
        self.assertEqual(len(self.partner.np_contact_ids), 1)

    def test_phone_is_normalized(self):
        rec = self._remember(dict(self.contact, phone="0501112233"))["contact"]
        self.assertEqual(rec.phone, "+380501112233")
        with self.assertRaises(ValidationError):
            rec.phone = "123"

    def test_incomplete_contact_is_skipped(self):
        for bad in ({}, dict(self.contact, last_name=""), dict(self.contact, first_name=None),
                    dict(self.contact, phone=""), dict(self.contact, phone="12345")):
            self.assertFalse(self._remember(bad)["contact"])
        self.assertFalse(self.partner.np_contact_ids)

    def test_two_equal_rows_by_hand_no_third_no_reorder(self):
        Contact = self.env["np.partner.contact"]
        a = Contact.create(dict(self.contact, partner_id=self.partner.id, sequence=5))
        b = Contact.create(dict(self.contact, partner_id=self.partner.id, sequence=7))
        found = self._remember(self.contact)["contact"]
        self.assertEqual(found, a)   # the top one
        self.assertEqual(self.partner.np_contact_ids, a | b)
        self.assertEqual((a.sequence, b.sequence), (5, 7))

    def test_ref_fields_are_not_touched(self):
        rec = self._remember(self.contact)["contact"]
        rec.write({"np_counterparty_ref": "cp-1", "np_contact_ref": "ct-1"})
        self.assertEqual(self._remember(self.contact)["contact"], rec)
        self.assertEqual((rec.np_counterparty_ref, rec.np_contact_ref), ("cp-1", "ct-1"))
        new = self._remember(dict(self.contact, last_name="Мельник"))["contact"]
        self.assertFalse(new.np_counterparty_ref or new.np_contact_ref)

    # ---- addresses ----

    def test_new_address_goes_on_top(self):
        first = self._remember(address=self.warehouse_addr)["address"]
        second = self._remember(address=self.street_addr)["address"]
        self.assertEqual(self.partner.np_address_ids[0], second)
        self.assertEqual(self.partner.np_address_ids[1], first)

    def test_same_branch_is_found(self):
        first = self._remember(address=self.warehouse_addr)["address"]
        self._remember(address=dict(self.warehouse_addr, warehouse_id=self.branch2.id))
        before = {r.id: r.sequence for r in self.partner.np_address_ids}
        found = self._remember(address=self.warehouse_addr)["address"]
        self.assertEqual(found, first)
        self.assertEqual(len(self.partner.np_address_ids), 2)
        self.assertEqual({r.id: r.sequence for r in self.partner.np_address_ids}, before)

    def test_other_branch_is_new(self):
        self._remember(address=self.warehouse_addr)
        self._remember(address=dict(self.warehouse_addr, warehouse_id=self.branch2.id))
        self.assertEqual(len(self.partner.np_address_ids), 2)

    def test_postomat(self):
        rec = self._remember(address={"kind": "postomat", "city_id": self.city.id,
                                      "warehouse_id": self.postomat.id})["address"]
        self.assertEqual((rec.kind, rec.warehouse_id), ("postomat", self.postomat))
        again = self._remember(address={"kind": "postomat", "city_id": self.city.id,
                                        "warehouse_id": self.postomat})["address"]   # a record is fine too
        self.assertEqual(again, rec)

    def test_street_address_key(self):
        first = self._remember(address=self.street_addr)["address"]
        same = self._remember(address=dict(self.street_addr, house=" 1 ", flat="5"))["address"]
        self.assertEqual(same, first)
        self.assertEqual((first.street_id, first.house, first.flat, first.note), (self.st_gor, "1", "5", False))
        for change in ({"flat": "6"}, {"flat": ""}, {"house": "2"}, {"street_id": self.st_zel.id},
                       {"city_id": self.city2.id, "street_id": self.st_kyiv.id}, {"note": "3 поверх"}):
            self._remember(address=dict(self.street_addr, **change))
        self.assertEqual(len(self.partner.np_address_ids), 7)

    def test_street_address_and_branch_do_not_mix(self):
        self._remember(address=self.warehouse_addr)
        self._remember(address=self.street_addr)
        self.assertEqual(len(self.partner.np_address_ids), 2)

    def test_incomplete_address_is_skipped(self):
        bad_addresses = (
            {}, {"kind": "warehouse", "city_id": self.city.id},
            {"kind": "warehouse", "warehouse_id": self.branch.id},
            {"kind": "warehouse", "city_id": self.city2.id, "warehouse_id": self.branch.id},  # wrong city
            {"kind": "address", "city_id": self.city.id, "street_id": self.st_gor.id},
            {"kind": "address", "city_id": self.city.id, "house": "1"},
            {"kind": "address", "city_id": self.city.id, "street_id": self.st_kyiv.id, "house": "1"},  # other city
            {"kind": "other", "city_id": self.city.id},
        )
        for bad in bad_addresses:
            self.assertFalse(self._remember(address=bad)["address"])
        self.assertFalse(self.partner.np_address_ids)

    def test_blocks_are_independent(self):
        self._remember(self.contact, self.warehouse_addr)
        result = self._remember(dict(self.contact, last_name="Мельник"), self.warehouse_addr)
        self.assertEqual(len(self.partner.np_contact_ids), 2)
        self.assertEqual(len(self.partner.np_address_ids), 1)
        self.assertEqual(result["contact"], self.partner.np_contact_ids[0])
        result = self._remember(self.contact, dict(self.warehouse_addr, warehouse_id=self.branch2.id))
        self.assertEqual(len(self.partner.np_contact_ids), 2)
        self.assertEqual(len(self.partner.np_address_ids), 2)
        # the old contact was found: the new one stays on top
        self.assertEqual(self.partner.np_contact_ids[0].last_name, "Мельник")
        self.assertEqual(self.partner.np_address_ids[0], result["address"])

    def test_only_one_block_given(self):
        result = self._remember(address=self.street_addr)
        self.assertFalse(result["contact"])
        self.assertTrue(result["address"])
        result = self._remember(contact=self.contact)
        self.assertFalse(result["address"])
        self.assertTrue(result["contact"])

    def test_test_and_production_data_do_not_mix(self):
        prod_city = self.env["np.city"].create({"ref": "city-1", "name": "Львів", "prod_environment": True})
        prod_branch = self.env["np.warehouse"].create({
            "ref": "wh-1", "name": "Відділення №1", "city_id": prod_city.id, "prod_environment": True})
        test_rec = self._remember(address=self.warehouse_addr)["address"]
        prod_rec = self._remember(address={"kind": "warehouse", "city_id": prod_city.id,
                                           "warehouse_id": prod_branch.id})["address"]
        self.assertNotEqual(test_rec, prod_rec)
        self.assertFalse(test_rec.prod_environment)
        self.assertTrue(prod_rec.prod_environment)
        self.assertEqual(self.partner.np_address_ids[0], prod_rec)

    def test_address_constraints(self):
        Address = self.env["np.partner.address"]
        with self.assertRaises(ValidationError):
            Address.create({"partner_id": self.partner.id, "kind": "warehouse", "city_id": self.city.id})
        with self.assertRaises(ValidationError):
            Address.create({"partner_id": self.partner.id, "kind": "warehouse",
                            "city_id": self.city2.id, "warehouse_id": self.branch.id})
        with self.assertRaises(ValidationError):
            Address.create({"partner_id": self.partner.id, "kind": "address", "city_id": self.city.id,
                            "house": "1"})   # no street

    def test_display_names(self):
        contact = self._remember(self.contact)["contact"]
        self.assertEqual(contact.display_name, "Коваль Ірина Петрівна, +380501112233")
        self.assertIn("Відділення №1", self._remember(address=self.warehouse_addr)["address"].display_name)
        self.assertIn("Городоцька", self._remember(address=self.street_addr)["address"].display_name)

    # ---- partners, rights ----

    def test_each_partner_has_its_own_book(self):
        other = self.env["res.partner"].create({"name": "Other"})
        self._remember(self.contact, self.warehouse_addr)
        self.assertFalse(other.np_contact_ids or other.np_address_ids)
        self._remember(self.contact, self.warehouse_addr, partner=other)
        self.assertEqual(len(other.np_contact_ids), 1)
        self.assertEqual(len(self.partner.np_contact_ids), 1)

    def test_deleting_partner_deletes_its_book(self):
        other = self.env["res.partner"].create({"name": "Other"})
        rec = self._remember(self.contact, partner=other)["contact"]
        other.unlink()
        self.assertFalse(rec.exists())

    def test_copied_partner_has_no_book(self):
        self._remember(self.contact, self.warehouse_addr)
        copy = self.partner.copy()
        self.assertFalse(copy.np_contact_ids or copy.np_address_ids)

    def test_salesman_remembers_without_partner_write_right(self):
        """A salesman cannot write to res.partner, but the method writes only to the new models."""
        salesman = self.env["res.users"].create({
            "name": "NP salesman", "login": "np_salesman_book",
            "group_ids": [(6, 0, [self.env.ref("sales_team.group_sale_salesman").id])]})
        partner = self.partner.with_user(salesman)
        with self.assertRaises(AccessError):
            partner.write({"comment": "x"})
        result = partner._np_remember_delivery(self.contact, self.warehouse_addr)
        self.assertTrue(result["contact"] and result["address"])
        # the same call again finds the rows (read right + the rows are visible)
        self.assertEqual(partner._np_remember_delivery(self.contact, self.warehouse_addr), result)
        # a salesman cannot delete rows (only partner managers can)
        with self.assertRaises(AccessError):
            result["contact"].unlink()

    def test_plain_user_cannot_write_book(self):
        user = self.env["res.users"].create({
            "name": "NP plain", "login": "np_plain_book",
            "group_ids": [(6, 0, [self.env.ref("base.group_user").id])]})
        rec = self._remember(self.contact)["contact"]
        self.assertEqual(rec.with_user(user).last_name, "Коваль")
        with self.assertRaises(AccessError):
            rec.with_user(user).last_name = "X"

    # ---- "Search via": the delivery method of the city / branch search ----

    def test_search_via_defaults_to_first_np_carrier(self):
        self.assertEqual(self.partner.np_search_carrier_id, self.carrier)
        self.assertEqual(self.partner.np_carrier_count, 1)
        prod = self.env["delivery.carrier"].create({
            "name": "NP prod", "delivery_type": "novaposhta", "product_id": self.carrier.product_id.id,
            "np_api_key_prod": "p", "prod_environment": True})
        self.partner.invalidate_recordset()
        self.assertEqual(self.partner.np_search_carrier_id, self.carrier)
        self.assertEqual(self.partner.np_carrier_count, 2)
        self.assertNotEqual(prod, self.partner.np_search_carrier_id)

    def test_rows_pass_the_chosen_carrier_to_the_search(self):
        """The list passes parent.np_search_carrier_id as np_carrier_id (the delivery window does the same)."""
        arch = self.env["res.partner"].get_view(view_type="form")["arch"]
        self.assertEqual(arch.count("'np_carrier_id': parent.np_search_carrier_id"), 3)   # city, branch, street
        self.assertIn("np_search_carrier_id", arch)

    def test_city_search_uses_the_chosen_carrier(self):
        prod = self.env["delivery.carrier"].create({
            "name": "NP prod", "delivery_type": "novaposhta", "product_id": self.carrier.product_id.id,
            "np_api_key_prod": "p", "prod_environment": True})
        call = "odoo.addons.delivery_novaposhta_ua.models.np_api_client.NpApiClient.call"
        rows = [{"Ref": "city-live", "Description": "Живе", "AreaDescription": "Область"}]
        with patch(call, return_value=rows) as mocked:
            res = call_kw(self.env["np.city"], "web_name_search", ["Жив"],
                          {"specification": {"display_name": {}}, "context": {"np_carrier_id": prod.id}})
        self.assertEqual(mocked.call_args[0][0], prod)
        city = self.env["np.city"].search([("ref", "=", "city-live")])
        self.assertEqual(len(res), 1)
        self.assertTrue(city.prod_environment)   # prod carrier: the city belongs to the production data

    def test_row_mode_comes_from_the_city(self):
        prod_city = self.env["np.city"].create({"ref": "city-p", "name": "Одеса", "prod_environment": True})
        prod_wh = self.env["np.warehouse"].create({
            "ref": "wh-p", "name": "Відділення №9", "city_id": prod_city.id, "prod_environment": True})
        test_row = self._remember(address=self.warehouse_addr)["address"]
        prod_row = self._remember(address={"kind": "warehouse", "city_id": prod_city.id,
                                           "warehouse_id": prod_wh.id})["address"]
        self.assertEqual((test_row.np_mode, prod_row.np_mode), ("test", "prod"))
        self.assertTrue(prod_row.prod_environment)

    def test_changing_search_via_does_not_change_rows(self):
        prod = self.env["delivery.carrier"].create({
            "name": "NP prod", "delivery_type": "novaposhta", "product_id": self.carrier.product_id.id,
            "np_api_key_prod": "p", "prod_environment": True})
        row = self._remember(address=self.warehouse_addr)["address"]
        contact = self._remember(self.contact)["contact"]
        before = (row.city_id, row.warehouse_id, row.prod_environment, row.sequence, contact.sequence)
        self.partner.np_search_carrier_id = prod   # not stored: only the search of the tab
        self.assertEqual(self.partner.np_search_carrier_id, prod)
        self.assertEqual(
            (row.city_id, row.warehouse_id, row.prod_environment, row.sequence, contact.sequence), before)
        self.assertEqual(self.partner.np_address_ids, row)
        self.assertFalse(self.env["res.partner"]._fields["np_search_carrier_id"].store)

    def test_deleted_city_or_branch_removes_saved_address(self):
        """Same as the order (its city / branch are emptied): a saved row without them is removed."""
        city = self.env["np.city"].create({"ref": "city-del", "name": "Тернопіль"})
        wh = self.env["np.warehouse"].create({"ref": "wh-del", "name": "Відділення №4", "city_id": city.id})
        row = self._remember(address={"kind": "warehouse", "city_id": city.id, "warehouse_id": wh.id})["address"]
        ruska = self.env["np.street"].create({"ref": "st-r", "name": "Руська", "city_id": city.id})
        street = self._remember(address={"kind": "address", "city_id": city.id, "street_id": ruska.id,
                                         "house": "3"})["address"]
        order = self._order()
        order.write({"np_city_id": city.id, "np_warehouse_id": wh.id})
        wh.unlink()
        self.assertFalse(row.exists())
        self.assertTrue(street.exists())
        self.assertFalse(order.np_warehouse_id)
        city.unlink()
        self.assertFalse(street.exists())
        self.assertFalse(order.np_city_id)

    # ---- 'Search More...' of 'From saved' in the delivery window ----

    def test_search_more_dialog_has_address_columns(self):
        """Without its own list view Odoo showed the ID column only (before 19.0.1.40.1)."""
        Address = self.env["np.partner.address"]
        arch = Address.get_views([(False, "list"), (False, "search")])["views"]
        columns = [f.get("name") for f in self._arch(arch["list"]["arch"]).iter("field")]
        for name in ("city_id", "kind", "warehouse_id", "street_id", "house", "flat", "note", "partner_id"):
            self.assertIn(name, columns)
        self.assertIn("display_name", [f.get("name") for f in self._arch(arch["search"]["arch"]).iter("field")])

    def test_name_search_by_street_city_and_branch(self):
        self._remember(address=self.street_addr)
        self._remember(address={"kind": "warehouse", "city_id": self.city2.id, "warehouse_id": self.branch_kyiv.id})
        self._remember(address={"kind": "postomat", "city_id": self.city.id, "warehouse_id": self.postomat.id})
        Address = self.env["np.partner.address"].with_context(active_test=False)
        domain = [("partner_id", "=", self.partner.id)]

        def found(text):
            return Address.browse([i for i, _n in Address.name_search(text, domain)])

        self.assertEqual(found("Городоц").street_id, self.st_gor)
        self.assertEqual(found("Київ").warehouse_id, self.branch_kyiv)
        self.assertEqual(found("Поштомат").warehouse_id, self.postomat)
        self.assertFalse(found("Неіснуюча"))

    def test_contact_search_more_dialog_and_text_search(self):
        Contact = self.env["np.partner.contact"]
        arch = Contact.get_views([(False, "list"), (False, "search")])["views"]
        columns = [f.get("name") for f in self._arch(arch["list"]["arch"]).iter("field")]
        for name in ("last_name", "first_name", "middle_name", "phone", "partner_id"):
            self.assertIn(name, columns)
        self.assertIn("display_name", [f.get("name") for f in self._arch(arch["search"]["arch"]).iter("field")])
        self._remember(contact=self.contact)
        self._remember(contact={"last_name": "Бондар", "first_name": "Олег", "phone": "+380671234567"})
        domain = [("partner_id", "=", self.partner.id)]

        def found(text):
            return Contact.browse([i for i, _n in Contact.name_search(text, domain)]).mapped("last_name")

        self.assertEqual(found("Коваль"), ["Коваль"])
        self.assertEqual(found("Олег"), ["Бондар"])
        self.assertEqual(found("0671234"), ["Бондар"])
        self.assertFalse(found("Неіснуючий"))

    def _arch(self, arch):
        return etree.fromstring(arch)


@tagged("post_install", "-at_install")
class TestNpPartnerAutofill(NpOrderCase):
    """Empty name / phone / email of a person card are filled from the top NP contact (form onchange)."""

    def _row(self, form, last="Коваль", first="Ірина", middle="Петрівна", phone="+380501112233", email=""):
        with form.np_contact_ids.new() as row:
            row.last_name, row.first_name, row.middle_name = last, first, middle
            row.phone = phone
            if email:
                row.email = email

    def test_empty_card_gets_name_phone_email(self):
        form = Form(self.env["res.partner"])
        self._row(form, email="ira@example.com")
        self.assertEqual(form.name, "Коваль Ірина Петрівна")
        # Odoo (phone_validation) shows it with spaces: compare the digits
        self.assertEqual(np_utils.normalize_phone(form.phone), "+380501112233")
        self.assertEqual(form.email, "ira@example.com")
        partner = form.save()
        self.assertEqual(partner.name, "Коваль Ірина Петрівна")
        self.assertEqual(len(partner.np_contact_ids), 1)

    def test_empty_email_is_not_touched(self):
        form = Form(self.env["res.partner"])
        form.email = "own@example.com"
        self._row(form)
        self.assertEqual(form.email, "own@example.com")
        form2 = Form(self.env["res.partner"])
        self._row(form2)
        self.assertFalse(form2.email)

    def test_filled_fields_are_not_overwritten(self):
        form = Form(self.env["res.partner"])
        form.name, form.phone, form.email = "Own Name", "+380671110000", "own@example.com"
        self._row(form, email="ira@example.com")
        self.assertEqual(form.name, "Own Name")
        self.assertEqual(np_utils.normalize_phone(form.phone), "+380671110000")
        self.assertEqual(form.email, "own@example.com")

    def test_company_is_not_changed(self):
        form = Form(self.env["res.partner"])
        form.company_type = "company"
        form.name = "ACME"
        self._row(form, email="ira@example.com")
        self.assertEqual(form.name, "ACME")
        self.assertFalse(form.phone)
        self.assertFalse(form.email)

    def test_top_row_is_used(self):
        form = Form(self.env["res.partner"])
        self._row(form, last="Перший", first="А", middle="")
        partner = form.save()
        # second row with a smaller sequence = the new top row; the filled name stays
        with Form(partner) as f:
            with f.np_contact_ids.new() as row:
                row.sequence = -5
                row.last_name, row.first_name, row.phone = "Верхній", "Б", "+380501112244"
            self.assertEqual(f.name, "Перший А")
        # the method itself takes the top row
        empty = self.env["res.partner"].new({"company_type": "person", "np_contact_ids": [
            (0, 0, {"sequence": 20, "last_name": "Нижній", "first_name": "В", "phone": "+380501110000"}),
            (0, 0, {"sequence": 5, "last_name": "Верхній", "first_name": "Б", "phone": "+380501112244"}),
        ]})
        self.assertEqual(empty._np_autofill_vals()["name"], "Верхній Б")

    def test_name_without_middle_has_no_extra_spaces(self):
        form = Form(self.env["res.partner"])
        self._row(form, last=" Коваль ", first="Ірина", middle="")
        self.assertEqual(form.name, "Коваль Ірина")

    def test_bare_prefix_phone_is_not_copied(self):
        form = Form(self.env["res.partner"])
        with form.np_contact_ids.new() as row:
            row.last_name, row.first_name = "Коваль", "Ірина"
        self.assertEqual(form.name, "Коваль Ірина")
        self.assertFalse(form.phone)

    def test_key_does_not_depend_on_email(self):
        partner = self.env["res.partner"].create({"name": "Клієнт"})
        row = self.env["np.partner.contact"].create({
            "partner_id": partner.id, "last_name": "Коваль", "first_name": "Ірина",
            "phone": "+380501112233", "email": " a@example.com "})
        self.assertEqual(row.email, "a@example.com")
        found = partner._np_remember_delivery(contact={
            "last_name": "Коваль", "first_name": "Ірина", "phone": "+380501112233"})["contact"]
        self.assertEqual(found, row)
        self.assertEqual(len(partner.np_contact_ids), 1)

    def test_programmatic_calls_do_not_change_the_card(self):
        partner = self.env["res.partner"].create({"name": "Клієнт"})
        partner._np_remember_delivery(contact={
            "last_name": "Коваль", "first_name": "Ірина", "phone": "+380501112233"})
        self.env["np.partner.contact"].create({
            "partner_id": partner.id, "last_name": "Інший", "first_name": "Х",
            "phone": "+380501112244", "email": "x@example.com"})
        self.assertEqual(partner.name, "Клієнт")
        self.assertFalse(partner.phone)
        self.assertFalse(partner.email)
