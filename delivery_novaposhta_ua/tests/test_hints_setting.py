"""'Show hints' of the Nova Poshta delivery method (19.0.1.58.0): blue hints are hidden when it is off,
yellow and red ones are shown always."""
from lxml import etree

from odoo.tests import Form, tagged

from .common import NpOrderCase

VIEWS = {
    "choose.delivery.carrier": "delivery.choose_delivery_carrier_view_form",
    "sale.order": "sale.view_order_form",
    "stock.picking": "stock.view_picking_form",
    "product.template": "product.product_template_form_view",
    "product.category": "product.product_category_form_view",
    "res.partner": "base.view_partner_form",
}
# how many blue hints of the module every view has
BLUE_COUNT = {"choose.delivery.carrier": 11, "sale.order": 2, "stock.picking": 1,
              "product.template": 2, "product.category": 1, "res.partner": 1}


@tagged("post_install", "-at_install")
class TestNpHintsSetting(NpOrderCase):

    def _wizard(self, order, carrier=None):
        return self.env["choose.delivery.carrier"].create(
            {"order_id": order.id, "carrier_id": (carrier or self.carrier).id})

    def _arch(self, model):
        return etree.fromstring(self.env[model].get_view(self.env.ref(VIEWS[model]).id)["arch"])

    def _np_alerts(self, root, color):
        """Alert blocks of the module: those with a Nova Poshta condition, field or name."""
        found = []
        for div in root.xpath("//div[contains(concat(' ', @class, ' '), ' alert-%s ')]" % color):
            marks = [div.get("name"), div.get("invisible")]
            marks += [f.get("name") for f in div.iter("field")]
            marks += [a.get("name") for a in div.iterancestors()]
            if any("np_" in (mark or "") for mark in marks):
                found.append(div)
        return found

    def _np_carrier(self, name, company=None, **vals):
        """Another Nova Poshta method; its company is the one of its delivery product."""
        product = self.env["product.product"].create(
            {"name": name, "type": "service", "company_id": company.id if company else False})
        return self.env["delivery.carrier"].create(
            {"name": name, "delivery_type": "novaposhta", "product_id": product.id, **vals})

    def _only(self, *carriers):
        """Archive the other Nova Poshta methods of the database."""
        found = self.env["delivery.carrier"].search([("delivery_type", "=", "novaposhta")])
        (found - self.env["delivery.carrier"].concat(*carriers)).active = False

    def _picking(self, **vals):
        warehouse = self.env["stock.warehouse"].search([("company_id", "=", self.env.company.id)], limit=1)
        return self.env["stock.picking"].create({"picking_type_id": warehouse.out_type_id.id, **vals})

    def _without_method(self):
        """Records with no Nova Poshta delivery method: they follow the methods of the company."""
        self.env.invalidate_all()
        order = self._order()
        fixed_order = self._order()
        fixed_order.carrier_id = self.fixed_carrier
        return [self.heavy.product_tmpl_id, self.env["product.category"].create({"name": "Cat"}), self.partner,
                order, fixed_order, self._picking(), self._picking(carrier_id=self.fixed_carrier.id)]

    def _shown(self, records):
        values = {record.np_show_hints for record in records}
        self.assertEqual(len(values), 1, [(r, r.np_show_hints) for r in records])
        return values.pop()

    def test_on_by_default_in_the_options_of_the_method(self):
        self.assertTrue(self.carrier.np_show_hints)
        root = etree.fromstring(self.env["delivery.carrier"].get_view(
            self.env.ref("delivery.view_delivery_carrier_form").id)["arch"])
        names = [f.get("name") for f in root.xpath("//group[@name='np_options']/field")]
        self.assertEqual(names[names.index("np_write_commitment_date") + 1], "np_show_hints")
        self.assertNotIn("np_show_hints", self.env["res.company"]._fields)

    def test_method_of_the_order_window_and_transfer(self):
        other = self._np_carrier("NP quiet", np_show_hints=False)
        order = self._order()
        for carrier, value in ((self.carrier, True), (other, False)):
            order.carrier_id = carrier
            self.assertEqual(order.np_show_hints, value)
            self.assertEqual(self._picking(carrier_id=carrier.id).np_show_hints, value)
            # the window takes its own method, not the one of the order
            for window_carrier, window_value in ((self.carrier, True), (other, False)):
                self.assertEqual(self._wizard(order, window_carrier).np_show_hints, window_value)
        # a change of the method itself is seen at once
        other.np_show_hints = True
        self.assertTrue(order.np_show_hints)

    def test_window_form(self):
        self.carrier.np_show_hints = False
        form = Form(self.env["choose.delivery.carrier"].with_context(
            default_order_id=self._order().id, default_carrier_id=self.carrier.id))
        self.assertFalse(form.np_show_hints)

    def test_without_a_method_hidden_only_when_all_are_off(self):
        other = self._np_carrier("NP second")
        self._only(self.carrier, other)
        for first, second, shown in ((True, True, True), (True, False, True), (False, True, True),
                                     (False, False, False)):
            self.carrier.np_show_hints = first
            other.np_show_hints = second
            self.assertEqual(self._shown(self._without_method()), shown, (first, second))
        # an archived method does not count
        other.np_show_hints = True
        other.active = False
        self.assertFalse(self._shown(self._without_method()))

    def test_without_any_nova_poshta_method(self):
        self.carrier.np_show_hints = False
        self._only()
        self.assertTrue(self._shown(self._without_method()))

    def test_new_records_in_forms(self):
        self.carrier.np_show_hints = False
        self._only(self.carrier)
        self.assertFalse(Form(self.env["product.template"]).np_show_hints)
        self.assertFalse(Form(self.env["product.category"]).np_show_hints)

    def test_methods_of_the_company(self):
        company = self.env.company
        other = self.env["res.company"].create({"name": "NP other company"})
        self.env.user.company_ids |= other
        mine = self._np_carrier("NP mine", company, np_show_hints=False)
        theirs = self._np_carrier("NP theirs", other, np_show_hints=True)
        self._only(mine, theirs)
        category = self.env["product.category"].create({"name": "Cat"})
        own = self.env["product.template"].create({"name": "Other's", "company_id": other.id})
        shared = (self.heavy.product_tmpl_id, self.partner, category)
        for record in shared:
            self.assertFalse(record.with_company(company).np_show_hints, record)
            self.assertTrue(record.with_company(other).np_show_hints, record)
        self.assertTrue(own.with_company(company).np_show_hints)   # its own company
        # a method of no company counts in every company
        common = self._np_carrier("NP common", np_show_hints=True)
        self.env.invalidate_all()
        self.assertTrue(category.with_company(company).np_show_hints)
        common.np_show_hints = False
        theirs.np_show_hints = False
        self.env.invalidate_all()
        self.assertFalse(own.np_show_hints)

    def test_only_blue_hints_follow_the_setting(self):
        for model, count in BLUE_COUNT.items():
            root = self._arch(model)
            self.assertTrue(root.xpath("//field[@name='np_show_hints']"), model)
            blue = self._np_alerts(root, "info")
            self.assertEqual(len(blue), count, model)
            for div in blue:
                self.assertTrue(div.get("invisible").startswith("not np_show_hints or "), etree.tostring(div)[:200])
            for color in ("warning", "danger", "success", "secondary"):
                for div in self._np_alerts(root, color):
                    if div.get("name") in ("np_currency_warning", "np_tires_kind_warning"):
                        self.assertTrue(div.get("invisible").startswith("np_show_hints or "))
                    else:
                        self.assertNotIn("np_show_hints", div.get("invisible") or "", etree.tostring(div)[:200])

    def test_three_hints_are_yellow_now(self):
        for model, name in (("choose.delivery.carrier", "np_sender_note"), ("sale.order", "np_sender_note"),
                            ("choose.delivery.carrier", "np_recipient_pays_note"),
                            ("stock.picking", "np_linked_arrived")):
            div = self._arch(model).xpath("//div[@name='%s']" % name)[0]
            self.assertIn("alert-warning", div.get("class"), name)
            self.assertNotIn("np_show_hints", div.get("invisible"), name)

    def test_tires_kind_warning_stays_without_hints(self):
        product = self.env["product.template"].create({"name": "Tire", "np_cargo_type": "TiresWheels"})
        self.assertTrue(product.np_tires_kind_warning)
        self.assertIn(product.np_tires_kind_warning, product.np_cargo_preview)
        product.np_cargo_type = "Parcel"
        self.assertFalse(product.np_tires_kind_warning)

    def test_currency_warning_stays_without_hints(self):
        order = self._order()
        wizard = self._wizard(order)
        self.assertEqual(wizard.np_currency_warning, self.carrier._np_currency_warning(order))
