"""Every screen of the module opens in the browser: the fields and the group-bys of every view (form, list,
search, kanban) exist in what the browser gets, the defaults of the search panel are valid, the delivery method
card of Apps opens the list of Nova Poshta methods, a new delivery method is made in both modes.
No call to Nova Poshta."""
import re

from lxml import etree

from odoo.tests import Form, TransactionCase, tagged
from odoo.tools.safe_eval import safe_eval

MODULE = "delivery_novaposhta_ua"
VIEW_TYPES = ("form", "list", "search", "kanban")


@tagged("post_install", "-at_install")
class TestViewsOpen(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.admin = cls.env.ref("base.user_admin")
        cls.env = cls.env(user=cls.admin, su=False)

    def _module_models(self):
        views = self.env["ir.model.data"].sudo().search(
            [("module", "=", MODULE), ("model", "=", "ir.ui.view")]).mapped(
            lambda d: self.env["ir.ui.view"].sudo().browse(d.res_id))
        return sorted({v.model for v in views if v.model})

    def _own_fields(self, arch):
        """Field nodes of the view itself (not of a list / form inside a relational field)."""
        for node in arch.iter("field"):
            parent = node.getparent()
            while parent is not None and parent.tag != "field":
                parent = parent.getparent()
            if parent is None:
                yield node.get("name")

    def _check_search_context(self, model, context, where):
        """search_default_<x> and group_by of an action context: x is a filter or a field of the search view,
        a selection value is one of the field."""
        res = self.env[model].get_views([(False, "search")])
        arch = etree.fromstring(res["views"]["search"]["arch"])
        fields = res["models"][model]["fields"]
        filters = {n.get("name") for n in arch.iter("filter")}
        for key, value in (context or {}).items():
            if key.startswith("search_default_"):
                name = key.removeprefix("search_default_")
                self.assertTrue(name in filters or name in fields, "%s: %s" % (where, key))
                if name in fields and fields[name]["type"] == "selection" and value not in (True, 1, False):
                    self.assertIn(value, [v for v, _l in fields[name]["selection"]], "%s: %s" % (where, key))
            if key == "group_by":
                for group in [value] if isinstance(value, str) else value:
                    self.assertIn(group.split(":")[0], fields, "%s: %s" % (where, key))

    def test_every_view_field_reaches_the_browser(self):
        models = self._module_models()
        self.assertIn("delivery.carrier", models)
        for model in models:
            for view_type in VIEW_TYPES:
                with self.subTest(model=model, view=view_type):
                    res = self.env[model].get_views([(False, view_type)])
                    arch = etree.fromstring(res["views"][view_type]["arch"])
                    fields = res["models"][model]["fields"]
                    for name in self._own_fields(arch):
                        self.assertIn(name, fields)
                    for node in arch.iter("filter"):
                        group = re.search(r"group_by['\"]\s*:\s*['\"]([\w.]+)", node.get("context") or "")
                        if group:
                            self.assertIn(group.group(1).split(":")[0], fields, node.get("name"))

    def test_every_action_and_menu_of_the_module_opens(self):
        data = self.env["ir.model.data"].sudo().search([("module", "=", MODULE)])
        actions = data.filtered(lambda d: d.model == "ir.actions.act_window").mapped(
            lambda d: self.env["ir.actions.act_window"].browse(d.res_id))
        menus = data.filtered(lambda d: d.model == "ir.ui.menu").mapped(
            lambda d: self.env["ir.ui.menu"].sudo().browse(d.res_id))
        self.assertTrue(menus)
        for menu in menus:
            self.assertEqual(menu.action._name, "ir.actions.act_window", menu.name)
            actions |= menu.action
        for action in actions:
            with self.subTest(action=action.name):
                values = action.read()[0]
                model = values["res_model"]
                view_types = [vt for _vid, vt in values["views"]] or values["view_mode"].split(",")
                self.env[model].get_views([(False, vt) for vt in view_types] + [(False, "search")])
                context = safe_eval(values.get("context") or "{}", {"uid": self.admin.id})
                self._check_search_context(model, context, action.name)
                if values.get("domain"):
                    self.env[model].search(safe_eval(values["domain"], {"uid": self.admin.id}), limit=1)

    def test_module_card_opens_the_nova_poshta_methods(self):
        """Apps → delivery providers → card of the module → 'Delivery methods' (the search default must be
        our delivery type, not the name of the module)."""
        module = self.env["ir.module.module"].sudo().search([("name", "=", MODULE)])
        action = module.action_view_delivery_methods()
        self.assertEqual(action["res_model"], "delivery.carrier")
        self.assertEqual(action["context"]["search_default_delivery_type"], "novaposhta")
        self._check_search_context("delivery.carrier", action["context"], "module card")
        carrier = Form(self.env["delivery.carrier"].with_context(action["context"]))
        self.assertEqual(carrier.delivery_type, "novaposhta")

    def test_new_delivery_method_in_both_modes(self):
        product = self.env["product.product"].sudo().create({"name": "NP delivery", "type": "service"})
        for prod in (False, True):
            with self.subTest(prod=prod):
                form = Form(self.env["delivery.carrier"].with_context(default_delivery_type="novaposhta"))
                form.name = "Nova Poshta %s" % ("production" if prod else "test")
                form.product_id = product
                self.assertEqual(form.np_emulator_url, "https://novaposhta.dzyga.ua")
                form.prod_environment = prod
                carrier = form.save()
                self.assertEqual((carrier.delivery_type, carrier.prod_environment), ("novaposhta", prod))
                self.assertEqual(carrier.np_emulator_url, "https://novaposhta.dzyga.ua")
                carrier.invalidate_recordset()
                Form(carrier)   # opens again
