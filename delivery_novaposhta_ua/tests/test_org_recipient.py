from unittest.mock import patch

from odoo.exceptions import UserError, ValidationError
from odoo.tests import Form, tagged

from ..models import np_utils
from ..models.np_api_client import NpApiError
from .common import NpOrderCase
from .test_api_client import POST, NpClientCase, _resp
from .test_ttn import CALL, NpWaybillCase
from .test_update import NpWindowCase, _FakeNp

CODE = "12345678"          # a valid EDRPOU (check digit)
FOP = "1759013776"         # a valid RNOKPP of a sole proprietor
BAD_CHECK = "30630058"     # 8 digits, wrong check digit
ORG_NAME = "ТОВ «Ромашка»"
OWNERSHIP = "Товариство з обмеженою відповідальністю"


def _org_row(code=CODE, ref="org-1"):
    """Answer of Counterparty.save Organization (Nova Poshta API docs)."""
    return [{"Ref": ref, "Description": ORG_NAME, "FirstName": ORG_NAME, "OwnershipForm": "of-1",
             "OwnershipFormDescription": OWNERSHIP, "EDRPOU": code, "CounterpartyType": "Organization"}]


def _contact_row(ref="cp-1"):
    """Answer of ContactPerson.save (Nova Poshta API docs)."""
    return [{"Ref": ref, "Description": "Іваненко Петро Олексійович", "LastName": "Іваненко",
             "FirstName": "Петро", "MiddleName": "Олексійович", "Phones": "380501234567", "Email": ""}]


def _fake_org_np(org=None, org_error=None):
    """side_effect for np.api.client.call: an organization recipient and its waybill."""
    calls = []

    def fake(carrier, model, method, props=None):
        calls.append((model, method, props))
        if (model, method) == ("Counterparty", "save"):
            if props.get("CounterpartyType") != "Organization":
                return [{"Ref": "rcp-1", "ContactPerson": {"data": [{"Ref": "rcp-contact-1"}]}}]
            if org_error:
                raise org_error
            return _org_row() if org is None else org
        if (model, method) == ("ContactPerson", "save"):
            return _contact_row()
        if (model, method) == ("InternetDocument", "save"):
            return [{"Ref": "doc-1", "IntDocNumber": "20450000000001", "CostOnSite": 75.2,
                     "EstimatedDeliveryDate": "21.11.2026"}]
        raise AssertionError("unexpected call %s.%s" % (model, method))
    fake.calls = calls
    return fake


@tagged("post_install", "-at_install")
class TestNpOrgCode(NpOrderCase):
    """The EDRPOU / RNOKPP code: format and check digit, checked without Nova Poshta."""

    def test_digits_and_check_digit(self):
        self.assertEqual(np_utils.edrpou_digits(" UA 1234-5678 "), CODE)
        self.assertEqual(np_utils.edrpou_digits(FOP), FOP)
        for wrong in ("1234567", "123456789", "12345678901", "1234567a", "", None):
            self.assertIsNone(np_utils.edrpou_digits(wrong), wrong)
        self.assertEqual(np_utils.normalize_edrpou("UA" + CODE), CODE)
        self.assertEqual(np_utils.normalize_edrpou(FOP), FOP)
        self.assertIsNone(np_utils.normalize_edrpou(BAD_CHECK))
        self.assertIsNone(np_utils.normalize_edrpou("1234567890"))

    def test_order_refuses_a_wrong_code(self):
        order = self._order()
        with self.assertRaises(ValidationError) as cm:
            order.write({"np_recipient_type": "Organization", "np_recipient_edrpou": "1234567"})
        self.assertIn("8 digits (EDRPOU) or 10 (RNOKPP)", str(cm.exception))
        with self.assertRaises(ValidationError) as cm:
            order.write({"np_recipient_type": "Organization", "np_recipient_edrpou": BAD_CHECK})
        self.assertIn("check digit", str(cm.exception))
        order.write({"np_recipient_type": "Organization", "np_recipient_edrpou": "UA " + CODE})
        self.assertEqual(order.np_recipient_edrpou, CODE)

    def test_code_is_required_for_an_organization(self):
        order = self._order()
        order.write({"np_delivery_kind": "warehouse", "np_city_id": self.city.id, "np_warehouse_id": self.branch.id,
                     "np_recipient_last_name": "Іваненко", "np_recipient_first_name": "Петро",
                     "np_recipient_phone": "0501234567"})
        self.assertEqual(order._np_missing_fields(), [])
        order.np_recipient_type = "Organization"
        self.assertEqual(order._np_missing_fields(), ["EDRPOU / RNOKPP code"])
        order.np_recipient_edrpou = FOP
        self.assertEqual(order._np_missing_fields(), [])
        self.assertEqual(order._np_recipient_label(), "Organization %s — Іваненко Петро" % FOP)

    def test_saved_contact_of_an_organization(self):
        Contact = self.env["np.partner.contact"]
        vals = {"partner_id": self.partner.id, "last_name": "Іваненко", "first_name": "Петро",
                "middle_name": "Олексійович", "phone": "0501234567"}
        person = Contact.create(vals)
        self.assertEqual(person.recipient_type, "PrivatePerson")
        org = Contact.create(dict(vals, recipient_type="Organization", edrpou="UA" + CODE))
        self.assertEqual(org.edrpou, CODE)
        self.assertNotEqual(org._np_key(), person._np_key())
        self.assertEqual(org.display_name, "Organization %s — Іваненко Петро Олексійович, +380501234567" % CODE)
        self.partner._np_remember_org_name(CODE, ORG_NAME)
        self.assertEqual(org.org_name, ORG_NAME)
        self.assertFalse(person.org_name)
        self.assertEqual(org.display_name, "%s (%s) — Іваненко Петро Олексійович, +380501234567" % (ORG_NAME, CODE))
        with self.assertRaises(ValidationError):
            Contact.create(dict(vals, recipient_type="Organization", edrpou=BAD_CHECK))
        # a private person keeps no code
        person.write({"recipient_type": "PrivatePerson", "edrpou": CODE})
        self.assertFalse(person.edrpou)


@tagged("post_install", "-at_install")
class TestNpOrgWaybill(NpWaybillCase):
    """Waybill for an organization: Counterparty.save Organization, ContactPerson.save, save. API mocked."""

    def _org_order(self, code=CODE):
        order = self._confirmed_order()
        order.write({"np_recipient_type": "Organization", "np_recipient_edrpou": code,
                     "np_recipient_last_name": "Іваненко", "np_recipient_first_name": "Петро",
                     "np_recipient_middle_name": "Олексійович", "np_recipient_phone": "0501234567"})
        return order

    def test_waybill_for_an_organization(self):
        order = self._org_order()
        self.env["np.partner.contact"].create({
            "partner_id": self.partner.id, "recipient_type": "Organization", "edrpou": CODE,
            "last_name": "Іваненко", "first_name": "Петро", "phone": "0501234567"})
        picking = order.picking_ids
        fake = _fake_org_np()
        with patch(CALL, side_effect=fake):
            self._validate(picking)
        self.assertEqual(picking.np_ttn_number, "20450000000001")
        self.assertEqual([c[:2] for c in fake.calls], [
            ("Counterparty", "save"), ("ContactPerson", "save"), ("InternetDocument", "save")])
        self.assertEqual(fake.calls[0][2], {"CounterpartyType": "Organization", "EDRPOU": CODE,
                                            "CounterpartyProperty": "Recipient"})
        self.assertEqual(fake.calls[1][2], {"CounterpartyRef": "org-1", "FirstName": "Петро",
                                            "LastName": "Іваненко", "MiddleName": "Олексійович",
                                            "Phone": "380501234567"})
        props = fake.calls[2][2]
        self.assertEqual((props["Recipient"], props["ContactRecipient"], props["RecipientsPhone"]),
                         ("org-1", "cp-1", "380501234567"))
        self.assertEqual((order.np_recipient_org_name, order.np_recipient_ownership), (ORG_NAME, OWNERSHIP))
        # the saved contact of this code shows the name now
        self.assertEqual(self.partner.np_contact_ids.org_name, ORG_NAME)
        summary = dict(picking._np_waybill_summary())
        self.assertEqual(summary["Recipient (from the order)"],
                         "%s (%s) — Іваненко Петро Олексійович" % (ORG_NAME, CODE))

    def test_counterparty_without_the_code_is_not_used(self):
        """NP may create the counterparty without the code (30000901811): no waybill then."""
        order = self._org_order()
        for row in (_org_row(code=""), _org_row(code="87654321"), [{"EDRPOU": CODE}]):
            fake = _fake_org_np(org=row)
            with patch(CALL, side_effect=fake), self.assertRaises(UserError):
                self._validate(order.picking_ids)
            self.assertNotIn(("InternetDocument", "save"), [c[:2] for c in fake.calls])
        self.assertFalse(order.picking_ids.np_ttn_number)

    def test_known_errors_have_clear_texts(self):
        order = self._org_order()
        cases = [("20000200231", "did not find an organization with the code %s" % CODE),
                 ("20000402599", "did not find an organization with the code %s" % CODE),
                 ("20000204116", "status 'terminated'"),
                 ("20000000000", "Nova Poshta error (Counterparty.save): other")]
        for code, text in cases:
            error = NpApiError("Nova Poshta error (Counterparty.save): other", [code])
            with patch(CALL, side_effect=_fake_org_np(org_error=error)), self.assertRaises(UserError) as cm:
                self._validate(order.picking_ids)
            self.assertIn(text, str(cm.exception))

    def test_private_person_as_before(self):
        order = self._confirmed_order()
        fake = _fake_org_np()
        with patch(CALL, side_effect=fake):
            self._validate(order.picking_ids)
        self.assertEqual([c[:2] for c in fake.calls], [("Counterparty", "save"), ("InternetDocument", "save")])
        self.assertEqual(fake.calls[0][2]["CounterpartyType"], "PrivatePerson")
        self.assertFalse(order.np_recipient_org_name)


@tagged("post_install", "-at_install")
class TestNpOrgWindow(NpOrderCase):
    """The recipient type in the 'Add shipping' window (no waybill, no network)."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env["res.partner"].create({"name": ORG_NAME, "is_company": True, "vat": "UA" + CODE})
        cls.company_no_code = cls.env["res.partner"].create({"name": "ТОВ Без коду", "is_company": True})

    def _form(self, order):
        return Form(self.env["choose.delivery.carrier"].with_context(
            default_order_id=order.id, default_carrier_id=self.carrier.id))

    def _fill(self, form):
        form.np_city_id = self.city
        form.np_warehouse_id = self.branch
        form.np_recipient_last_name = "Іваненко"
        form.np_recipient_first_name = "Петро"
        form.np_recipient_phone = "0501234567"

    def _fill_place(self, form):
        form.np_city_id = self.city
        form.np_warehouse_id = self.branch

    def _contact(self, partner, **vals):
        return self.env["np.partner.contact"].create(dict({
            "partner_id": partner.id, "last_name": "Іваненко", "first_name": "Петро",
            "phone": "0501234567"}, **vals))

    def test_private_person_by_default(self):
        form = self._form(self._order())
        self.assertEqual(form.np_recipient_type, "PrivatePerson")
        self.assertFalse(form.np_recipient_edrpou)
        self.assertFalse(form.np_recipient_type_hint or form.np_recipient_code_missing)

    def test_company_with_code_is_an_organization(self):
        form = self._form(self._order(self.company))
        self.assertEqual((form.np_recipient_type, form.np_recipient_edrpou), ("Organization", CODE))
        self.assertIn("customer is a company", form.np_recipient_type_hint)
        self.assertFalse(form.np_recipient_code_missing)
        self.assertFalse(form.np_recipient_org_name)
        # switched by hand: a private person, the hint goes
        form.np_recipient_type = "PrivatePerson"
        self.assertFalse(form.np_recipient_type_hint)

    def test_company_without_code(self):
        order = self._order(self.company_no_code)
        form = self._form(order)
        self.assertEqual(form.np_recipient_type, "Organization")
        self.assertFalse(form.np_recipient_edrpou)
        self.assertIn("'Tax ID' of the customer card is empty", form.np_recipient_code_missing)
        self._fill(form)
        form.np_recipient_edrpou = FOP   # the form itself refuses to save an empty required code
        wiz = form.save()
        wiz.np_recipient_edrpou = False
        with self.assertRaises(UserError) as cm:
            wiz.button_confirm()
        self.assertIn("Enter the EDRPOU / RNOKPP code", str(cm.exception))
        wiz.np_recipient_edrpou = FOP
        wiz.button_confirm()
        self.assertEqual((order.np_recipient_type, order.np_recipient_edrpou), ("Organization", FOP))
        # the customer card is not changed; the contact person is saved with the code
        self.assertFalse(self.company_no_code.vat)
        row = self.company_no_code.np_contact_ids
        self.assertEqual((row.recipient_type, row.edrpou, row.last_name), ("Organization", FOP, "Іваненко"))

    def test_code_error_under_the_field(self):
        form = self._form(self._order(self.company_no_code))
        form.np_recipient_edrpou = "1234567"
        self.assertIn("8 digits (EDRPOU) or 10 (RNOKPP)", form.np_recipient_code_error)
        form.np_recipient_edrpou = BAD_CHECK
        self.assertIn("check digit", form.np_recipient_code_error)
        form.np_recipient_edrpou = "UA " + CODE
        self.assertEqual(form.np_recipient_edrpou, CODE)
        self.assertFalse(form.np_recipient_code_error)

    def test_company_contacts_are_its_contact_persons(self):
        """The case of the manual check: a company with its code in 'Tax ID' and a contact typed in its card
        with the default type 'Private person' (or saved before 19.0.1.51.0). The window takes the top row
        as the contact person of the organization; choosing a row fills only the name and the phone."""
        company = self.env["res.partner"].create({"name": "ТОВ «Нова Пошта»", "is_company": True,
                                                  "vat": "44440008"})
        top = self._contact(company, last_name="Лисенко", first_name="Остап", middle_name="Іванович",
                            phone="+380660000044", recipient_type="PrivatePerson", sequence=1)
        other = self._contact(company, last_name="Петренко", first_name="Олена", phone="0671234567",
                              recipient_type="Organization", edrpou=FOP, sequence=5)
        self.assertEqual(top.display_name, "Лисенко Остап Іванович, +380660000044")
        order = self._order(company)
        form = self._form(order)
        self.assertEqual((form.np_recipient_type, form.np_recipient_edrpou), ("Organization", "44440008"))
        self.assertEqual(form.np_saved_contact_id, top)
        self.assertEqual((form.np_recipient_last_name, form.np_recipient_first_name, form.np_recipient_middle_name,
                          form.np_recipient_phone), ("Лисенко", "Остап", "Іванович", "+380660000044"))
        self.assertIn("customer is a company", form.np_recipient_type_hint)
        # another row: only the name and the phone change (not the type, not the code of the card)
        form.np_saved_contact_id = other
        self.assertEqual((form.np_recipient_type, form.np_recipient_edrpou, form.np_recipient_last_name,
                          form.np_recipient_phone), ("Organization", "44440008", "Петренко", "+380671234567"))
        form.np_saved_contact_id = top
        self.assertEqual((form.np_recipient_type, form.np_recipient_edrpou, form.np_recipient_last_name),
                         ("Organization", "44440008", "Лисенко"))
        self._fill_place(form)
        form.save().button_confirm()
        self.assertEqual((order.np_recipient_type, order.np_recipient_edrpou), ("Organization", "44440008"))
        # the same person is not saved again
        self.assertEqual(company.np_contact_ids, top | other)
        self.assertEqual(company.vat, "44440008")   # the card is not changed

    def test_new_contact_of_a_company_card(self):
        """A row typed in the card of a company: type 'Organization' by default, no code needed."""
        with Form(self.company) as card:
            with card.np_contact_ids.new() as row:
                row.last_name = "Лисенко"
                row.first_name = "Остап"
                row.phone = "0660000044"
        row = self.company.np_contact_ids
        self.assertEqual((row.recipient_type, row.edrpou), ("Organization", False))
        with Form(self.partner) as card:
            with card.np_contact_ids.new() as row:
                row.last_name = "Коваль"
                row.first_name = "Ірина"
                row.phone = "0501112233"
        self.assertEqual(self.partner.np_contact_ids.recipient_type, "PrivatePerson")

    def test_company_without_code_keeps_the_code_empty(self):
        """No code in 'Tax ID': the contact person is filled in, the code is typed by hand."""
        self._contact(self.company_no_code, recipient_type="Organization", edrpou=FOP)
        form = self._form(self._order(self.company_no_code))
        self.assertEqual((form.np_recipient_type, form.np_recipient_last_name), ("Organization", "Іваненко"))
        self.assertFalse(form.np_recipient_edrpou)
        self.assertTrue(form.np_recipient_code_missing)

    def test_choosing_an_organization_contact(self):
        person = self._contact(self.partner, last_name="Гордієнко", first_name="Олена", sequence=1)
        org = self._contact(self.partner, recipient_type="Organization", edrpou=CODE, sequence=5)
        form = self._form(self._order())
        self.assertEqual((form.np_saved_contact_id, form.np_recipient_type), (person, "PrivatePerson"))
        form.np_saved_contact_id = org
        self.assertEqual((form.np_recipient_type, form.np_recipient_edrpou, form.np_recipient_last_name),
                         ("Organization", CODE, "Іваненко"))
        self.assertIn("taken from the saved contact", form.np_recipient_type_hint)
        form.np_saved_contact_id = person
        self.assertEqual((form.np_recipient_type, form.np_recipient_last_name), ("PrivatePerson", "Гордієнко"))

    def test_private_person_keeps_no_code(self):
        order = self._order(self.company)
        form = self._form(order)
        self._fill(form)
        form.np_recipient_type = "PrivatePerson"
        form.save().button_confirm()
        self.assertEqual((order.np_recipient_type, order.np_recipient_edrpou), ("PrivatePerson", False))
        # the list of a company holds only its contact persons
        self.assertEqual(self.company.np_contact_ids.recipient_type, "Organization")

    def test_organization_name_of_the_order(self):
        """The window shows the NP name of the order's organization while the code is the same."""
        order = self._order(self.company)
        order.write({"np_recipient_type": "Organization", "np_recipient_edrpou": CODE,
                     "np_recipient_org_name": ORG_NAME, "np_recipient_ownership": OWNERSHIP})
        form = self._form(order)
        form.np_recipient_edrpou = CODE
        self.assertEqual((form.np_recipient_org_name, form.np_recipient_ownership), (ORG_NAME, OWNERSHIP))
        form.np_recipient_edrpou = FOP
        self.assertFalse(form.np_recipient_org_name)
        self._fill(form)
        form.save().button_confirm()
        # another code: the name of the old one is dropped (the waybill brings the new one)
        self.assertEqual(order.np_recipient_edrpou, FOP)
        self.assertFalse(order.np_recipient_org_name or order.np_recipient_ownership)

    def test_non_cash_by_the_recipient_note(self):
        form = self._form(self._order(self.company))
        form.np_payer_type = "Recipient"
        form.np_doc_payment_method = "NonCash"
        self.assertIn("contract with Nova Poshta", form.np_noncash_recipient_note)
        form.np_recipient_type = "PrivatePerson"
        self.assertFalse(form.np_noncash_recipient_note)


@tagged("post_install", "-at_install")
class TestNpOrgUpdate(NpWindowCase):
    """A created waybill of a private person changed to an organization from the window. API mocked."""

    def _fake(self, org_error=None):
        fake = _FakeNp(self.old)
        base = fake.__call__

        def call(carrier, model, method, props=None):
            if (model, method) == ("Counterparty", "save") and props.get("CounterpartyType") == "Organization":
                fake.calls.append((model, method, props))
                if org_error:
                    raise org_error
                return _org_row()
            if (model, method) == ("ContactPerson", "save"):
                fake.calls.append((model, method, props))
                return _contact_row()
            return base(carrier, model, method, props)
        call.fake = fake
        return call

    def test_old_order_without_type_is_the_same(self):
        """An order saved before the type existed (empty): a private person, nothing to send."""
        self.order.write({"np_recipient_type": False})
        wiz = self._window()
        self.assertEqual(wiz.np_recipient_type, "PrivatePerson")
        self.assertEqual(wiz.np_waybill_status, "same")

    def test_change_to_an_organization(self):
        call = self._fake()
        wiz = self._window(np_recipient_type="Organization", np_recipient_edrpou=CODE)
        self.assertEqual(wiz.np_waybill_status, "update")
        with patch(CALL, side_effect=call):
            wiz.button_confirm()
        fake = call.fake
        self.assertEqual([c[:2] for c in fake.calls if c[1] == "save"],
                         [("Counterparty", "save"), ("ContactPerson", "save")])
        self.assertEqual((fake.sent["Recipient"], fake.sent["ContactRecipient"]), ("org-1", "cp-1"))
        self.assertEqual((self.order.np_recipient_type, self.order.np_recipient_edrpou), ("Organization", CODE))
        self.assertEqual((self.order.np_recipient_org_name, self.order.np_recipient_ownership), (ORG_NAME, OWNERSHIP))
        self.assertIn("Recipient: Шевченко Тарас → Organization %s — Шевченко Тарас" % CODE, self._note())

    def test_organization_not_found_reopens_the_window(self):
        call = self._fake(org_error=NpApiError("Nova Poshta error (Counterparty.save): no", ["20000200231"]))
        wiz = self._window(np_recipient_type="Organization", np_recipient_edrpou=CODE)
        with patch(CALL, side_effect=call):
            result = wiz.button_confirm()
        self.assertIn("did not find an organization with the code %s" % CODE, self._reopened(wiz, result))
        self.assertIsNone(call.fake.sent)   # no InternetDocument.update
        self.assertFalse(self.order.np_recipient_type == "Organization")


@tagged("post_install", "-at_install")
class TestNpClientErrorCodes(NpClientCase):
    def test_error_codes_are_kept(self):
        resp = _resp({"success": False, "errors": ["Organization does not exist"], "errorCodes": [20000200231],
                      "data": []})
        with patch(POST, return_value=resp), self.assertRaises(NpApiError) as cm:
            self.client.call(self.carrier, "Counterparty", "save")
        self.assertEqual(cm.exception.error_codes, ("20000200231",))
        self.assertIn("Organization does not exist", str(cm.exception))


@tagged("post_install", "-at_install")
class TestNpOrgLayout(NpOrderCase):
    """Where the recipient type, the code and the hints are (mock-ups 29, 31-36). No network."""

    def _arch(self, model, xmlid):
        from lxml import etree
        return etree.fromstring(self.env[model].get_view(self.env.ref(xmlid).id)["arch"])

    def test_window_recipient_block(self):
        arch = self._arch("choose.delivery.carrier", "delivery.choose_delivery_carrier_view_form")
        group = arch.xpath("//group[@name='np_recipient']")[0]
        names = [n.get("name") for n in group.iter("field")]
        order = ["np_saved_contact_id", "np_recipient_type", "np_recipient_edrpou", "np_recipient_org_name",
                 "np_recipient_ownership", "np_recipient_last_name"]
        self.assertEqual([n for n in names if n in order], order)
        self.assertEqual(group.xpath(".//field[@name='np_recipient_type']")[0].get("widget"), "radio")
        hints = arch.xpath("//div[@name='np_hints']")[0]
        for name in ("np_recipient_type_hint", "np_recipient_code_missing", "np_noncash_recipient_note"):
            self.assertTrue(hints.xpath(".//div[@name='%s']" % name), name)

    def test_order_tab_recipient_group(self):
        arch = self._arch("sale.order", "delivery_novaposhta_ua.view_order_form_novaposhta")
        group = arch.xpath("//group[@name='np_recipient']")[0]
        names = [n.get("name") for n in group.iter("field")]
        self.assertEqual(names[:5], ["np_recipient_type", "np_recipient_edrpou", "np_recipient_org_name",
                                     "np_recipient_ownership", "np_recipient_last_name"])

    def test_company_card_hints(self):
        arch = self._arch("res.partner", "base.view_partner_form")
        page = arch.xpath("//page[@name='novaposhta']")[0]
        self.assertEqual(page.xpath(".//div[@name='np_company_code_hint']")[0].get("invisible"),
                         "not np_show_hints or not is_company or not vat")
        self.assertEqual(page.xpath(".//div[@name='np_company_no_code_hint']")[0].get("invisible"),
                         "not is_company or vat")
        titles = [s.get("string") for s in page.iter("separator")]
        self.assertIn("NP contacts — contact persons of the organization", titles)
