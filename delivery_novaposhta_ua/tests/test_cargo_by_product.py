"""Cargo type and kind of tires/wheels on the product and the category (19.0.1.54.0): the chains product ->
category -> parent (-> delivery method for the type), the placeholders of the empty fields, the blue line of
the product form, the fields in the forms."""
from unittest.mock import patch

from lxml import etree

from odoo.tests import Form, TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestNpCargoByProductChain(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        Kinds = cls.env["np.tires.wheels"]
        cls.tyre = Kinds.create({"ref": "cbp-1", "name": "Шина легкова R 15-17", "weight": 9.5, "kind": "Tires",
                                 "prod_environment": True})
        cls.tyre_big = Kinds.create({"ref": "cbp-2", "name": "Шина легкова R 18-19", "weight": 12.0,
                                     "kind": "Tires", "prod_environment": True})
        Category = cls.env["product.category"]
        cls.goods = Category.create({"name": "Goods test"})
        cls.dishes = Category.create({"name": "Посуд", "parent_id": cls.goods.id, "np_cargo_type": "Parcel"})
        cls.cups = Category.create({"name": "Чашки", "parent_id": cls.dishes.id})
        cls.auto = Category.create({"name": "Автотовари", "parent_id": cls.goods.id})
        cls.tires = Category.create({"name": "Шини легкові", "parent_id": cls.auto.id,
                                     "np_cargo_type": "TiresWheels", "np_tires_wheels_id": cls.tyre.id})
        cls.winter = Category.create({"name": "Зимові", "parent_id": cls.tires.id})
        cls.cup = cls.env["product.template"].create({"name": "Чашка 300 мл", "type": "consu",
                                                      "categ_id": cls.cups.id})
        cls.tire = cls.env["product.template"].create({"name": "Шина 205/55 R16", "type": "consu",
                                                       "categ_id": cls.winter.id})

    def test_type_product_category_parent_carrier(self):
        self.assertEqual(self.cup._np_cargo_type_source(), ("Parcel", self.dishes))
        self.cup.np_cargo_type = "Documents"
        self.assertEqual(self.cup._np_cargo_type_source(), ("Documents", "product"))
        self.cup.np_cargo_type = False
        self.cups.np_cargo_type = "Pallet"
        self.assertEqual(self.cup._np_cargo_type_source(), ("Pallet", self.cups))   # the child wins
        self.cups.np_cargo_type = self.dishes.np_cargo_type = False
        self.assertEqual(self.cup._np_cargo_type_source(), (False, "carrier"))
        self.cup.categ_id = False
        self.assertEqual(self.cup._np_cargo_type_source(), (False, "carrier"))

    def test_kind_product_category_parent(self):
        self.assertEqual(self.tire._np_tires_kind_source(), (self.tyre, self.tires))
        self.winter.np_tires_wheels_id = self.tyre_big
        self.assertEqual(self.tire._np_tires_kind_source(), (self.tyre_big, self.winter))
        self.tire.np_tires_wheels_id = self.tyre
        self.assertEqual(self.tire._np_tires_kind_source(), (self.tyre, "product"))   # the product wins
        self.tire.np_tires_wheels_id = self.winter.np_tires_wheels_id = self.tires.np_tires_wheels_id = False
        self.assertEqual(self.tire._np_tires_kind_source(), (self.env["np.tires.wheels"], None))

    def test_kind_of_another_type_is_not_used(self):
        """A kind left on a product or a category of another type is hidden and never used."""
        self.cup.np_tires_wheels_id = self.tyre
        self.assertFalse(self.cup._np_tires_kind_source()[0])
        self.tire.np_cargo_type = "Parcel"
        self.assertFalse(self.tire._np_tires_kind_source()[0])
        self.tire.np_cargo_type = False
        self.winter.np_cargo_type = "Parcel"     # the kind of the parent 'Tires' is not for this subcategory
        self.assertFalse(self.tire._np_tires_kind_source()[0])
        self.tire.np_cargo_type = "TiresWheels"  # the product goes as tires again: the parent's kind counts
        self.assertEqual(self.tire._np_tires_kind_source(), (self.tyre, self.tires))

    def test_effective_type_and_placeholders(self):
        self.assertEqual(self.cup.np_cargo_type_effective, "Parcel")
        self.assertEqual(self.cup.np_cargo_type_placeholder, "As in the category: Parcels and cargo")
        self.assertEqual(self.tire.np_cargo_type_effective, "TiresWheels")
        self.assertEqual(self.tire.np_tires_placeholder, "As in the category: Шина легкова R 15-17")
        self.assertEqual(self.winter.np_cargo_type_placeholder, "As in the parent category: Tires and wheels")
        self.assertEqual(self.winter.np_tires_placeholder, "As in the parent category: Шина легкова R 15-17")
        self.assertEqual(self.goods.np_cargo_type_placeholder, "As in the delivery method")
        self.dishes.np_cargo_type = False
        self.cup.invalidate_recordset()
        self.assertEqual(self.cup.np_cargo_type_placeholder, "As in the delivery method")
        self.tires.np_tires_wheels_id = False
        self.tire.invalidate_recordset()
        self.assertEqual(self.tire.np_tires_placeholder, "Choose the kind")

    def test_empty_production_directory_asks_to_load_it(self):
        """Only the production kinds are offered: none loaded -> the placeholder asks to load the directory
        (kinds of the test mode do not count)."""
        self.env["np.tires.wheels"].search([("prod_environment", "=", True)]).unlink()
        self.env["np.tires.wheels"].create({"ref": "cbp-t", "name": "R14", "kind": "Tires"})
        self.tire.invalidate_recordset()
        self.assertEqual(self.tire.np_tires_placeholder,
                         "Load the directories (delivery method, 'Load tires and wheels')")
        self.winter.invalidate_recordset()
        self.assertEqual(self.winter.np_tires_placeholder,
                         "Load the directories (delivery method, 'Load tires and wheels')")

    def test_kind_field_offers_production_kinds_only(self):
        for model in ("product.template", "product.category"):
            self.assertEqual(self.env[model]._fields["np_tires_wheels_id"].domain,
                             [("prod_environment", "=", True)], model)

    def test_preview_line(self):
        self.assertEqual(self.cup.np_cargo_preview,
                         "Cargo type in the waybill: Parcels and cargo (from the category 'Посуд').")
        self.cup.np_cargo_type = "Documents"
        self.assertEqual(self.cup.np_cargo_preview, "Cargo type in the waybill: Documents (set on the product).")
        self.cup.write({"np_cargo_type": False, "categ_id": self.goods.id})
        self.assertEqual(self.cup.np_cargo_preview, "Cargo type in the waybill: as in the delivery method.")
        self.assertEqual(
            self.tire.np_cargo_preview,
            "Cargo type in the waybill: Tires and wheels (from the category 'Шини легкові'). The table of kinds "
            "gets: Шина легкова R 15-17 × the quantity of the order line (kind of the category 'Шини легкові').")
        self.tire.write({"np_cargo_type": "TiresWheels", "np_tires_wheels_id": self.tyre_big.id})
        self.assertEqual(
            self.tire.np_cargo_preview,
            "Cargo type in the waybill: Tires and wheels (set on the product). The table of kinds gets: "
            "Шина легкова R 18-19 × the quantity of the order line (kind of the product).")
        self.tire.np_tires_wheels_id = self.tires.np_tires_wheels_id = False
        self.assertIn("is not set on the product or its category", self.tire.np_cargo_preview)

    def test_form_onchange_shows_the_kind_only_for_tires(self):
        form = Form(self.cup)
        self.assertEqual(form.np_cargo_type_effective, "Parcel")
        form.np_cargo_type = "TiresWheels"
        self.assertEqual(form.np_cargo_type_effective, "TiresWheels")
        self.assertIn("Tires and wheels (set on the product)", form.np_cargo_preview)
        form.np_tires_wheels_id = self.tyre
        form.save()
        self.assertEqual(self.cup._np_tires_kind_source(), (self.tyre, "product"))

    def test_kind_deleted_from_the_directory_leaves_the_field_empty(self):
        self.tires.np_tires_wheels_id = self.tyre_big
        self.tire.np_tires_wheels_id = self.tyre_big
        self.tyre_big.unlink()
        self.assertFalse(self.tire.np_tires_wheels_id)
        self.assertFalse(self.tires.np_tires_wheels_id)


CALL = "odoo.addons.delivery_novaposhta_ua.models.np_api_client.NpApiClient.call"


@tagged("post_install", "-at_install")
class TestNpCargoKindList(TransactionCase):
    """The dropdown 'Tires/wheels kind' of the product and the category (fix after the check of 19.0.1.54.0):
    the directory search guessed the first delivery method with a key; a test one added 'test data only' to
    the domain 'production only' of the field, and the list was empty although 18 kinds were loaded."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        ship = cls.env["product.product"].create({"name": "NP delivery", "type": "service"})
        # the only Nova Poshta method with a key is a test one (as in np_dev: id 2, test, first)
        cls.env["delivery.carrier"].search([("delivery_type", "=", "novaposhta")]).active = False
        cls.test_carrier = cls.env["delivery.carrier"].create({
            "name": "Nova Poshta test", "delivery_type": "novaposhta", "product_id": ship.id,
            "np_api_key_test": "k"})
        Kinds = cls.env["np.tires.wheels"]
        Kinds.search([]).unlink()
        cls.prod_kinds = Kinds.create([
            {"ref": "kl-1", "name": "Шина легкова R 15-17", "kind": "Tires", "prod_environment": True},
            {"ref": "kl-2", "name": "Диск легковий R 15-17", "kind": "Wheels", "prod_environment": True}])
        cls.test_kind = Kinds.create({"ref": "kl-1", "name": "R16", "kind": "Tires"})
        cls.categ = cls.env["product.category"].create({"name": "Шини", "np_cargo_type": "TiresWheels"})
        cls.tire = cls.env["product.template"].create({"name": "Шина", "type": "consu", "categ_id": cls.categ.id})

    def _dropdown(self, model, name=""):
        """What the form sends: the domain of the field and the context of the field in the view."""
        field = self.env[model]._fields["np_tires_wheels_id"]
        arch = etree.fromstring(self.env[model].get_view(self.env.ref(
            "product.product_template_form_view" if model == "product.template"
            else "product.product_category_form_view").id)["arch"])
        context = arch.xpath("//field[@name='np_tires_wheels_id']")[0].get("context")
        self.assertEqual(context, "{'np_cache_only': True}", model)
        return self.env["np.tires.wheels"].with_context(np_cache_only=True).name_search(name, field.domain)

    def test_production_kinds_are_listed_with_a_test_delivery_method(self):
        for model in ("product.template", "product.category"):
            with patch(CALL) as call:
                found = self._dropdown(model)
            call.assert_not_called()
            self.assertEqual({i for i, _n in found}, set(self.prod_kinds.ids), model)   # no test kind
            self.assertEqual([n for _i, n in self._dropdown(model, "Диск")], ["Диск легковий R 15-17"], model)

    def test_empty_test_cache_does_not_ask_np(self):
        """Before the fix an empty cache of the guessed (test) method made the product form call the API."""
        self.test_kind.unlink()
        with patch(CALL) as call:
            found = self._dropdown("product.template")
        call.assert_not_called()
        self.assertEqual({i for i, _n in found}, set(self.prod_kinds.ids))

    def test_delivery_window_search_is_not_changed(self):
        """Without the context the directory still follows the delivery method (the window, the carrier)."""
        found = self.env["np.tires.wheels"].with_context(np_carrier_id=self.test_carrier.id).name_search("")
        self.assertEqual([i for i, _n in found], self.test_kind.ids)

    def test_placeholder_loaded_and_empty(self):
        self.assertEqual(self.tire.np_tires_placeholder, "Choose the kind")
        self.assertEqual(self.categ.np_tires_placeholder, "Choose the kind")
        self.prod_kinds.unlink()          # only the test kind is left: the production directory is empty
        self.tire.invalidate_recordset()
        self.categ.invalidate_recordset()
        loading = "Load the directories (delivery method, 'Load tires and wheels')"
        self.assertEqual(self.tire.np_tires_placeholder, loading)
        self.assertEqual(self.categ.np_tires_placeholder, loading)


@tagged("post_install", "-at_install")
class TestNpCargoByProductViews(TransactionCase):

    def _arch(self, model, xmlid):
        return etree.fromstring(self.env[model].get_view(self.env.ref(xmlid).id)["arch"])

    def _check_block(self, root):
        for name, placeholder in (("np_cargo_type", "np_cargo_type_placeholder"),
                                  ("np_tires_wheels_id", "np_tires_placeholder")):
            field = root.xpath("//field[@name='%s']" % name)[0]
            self.assertIn("'placeholder_field': '%s'" % placeholder, field.get("options"), name)
            self.assertTrue(root.xpath("//field[@name='%s']" % placeholder), placeholder)  # loaded for it
        tires = root.xpath("//div[@name='np_tires_block']")[0]
        self.assertEqual(tires.get("invisible"), "np_cargo_type_effective != 'TiresWheels'")
        label = root.xpath("//label[@for='np_tires_wheels_id']")[0]
        self.assertEqual(label.get("invisible"), "np_cargo_type_effective != 'TiresWheels'")
        self.assertTrue(root.xpath("//field[@name='np_cargo_type_effective']"))

    def test_product_form(self):
        root = self._arch("product.template", "product.product_template_form_view")
        left = root.xpath("//group[@name='np_product_left']")[0]
        self.assertEqual([f.get("name") for f in left.iter("field")][-2:], ["np_cargo_type", "np_tires_wheels_id"])
        self._check_block(root)
        hints = root.xpath("//div[@name='np_product_hints']")[0]
        boxes = [div.get("name") for div in hints.xpath("./div")]
        self.assertLess(boxes.index("np_cargo_preview"), boxes.index("np_description_preview"))
        self.assertIn("alert-info", hints.xpath("./div[@name='np_cargo_preview']")[0].get("class"))

    def test_category_form(self):
        root = self._arch("product.category", "product.product_category_form_view")
        block = root.xpath("//group[@name='np_category']")[0]
        self.assertEqual([f.get("name") for f in block.iter("field")][:3],
                         ["np_description", "np_cargo_type", "np_tires_wheels_id"])
        self._check_block(root)
        rule = root.xpath("//div[@name='np_tires_rule']")[0]
        self.assertIn("alert-info", rule.get("class"))
        self.assertEqual(rule.get("invisible"), "not np_show_hints or np_cargo_type_effective != 'TiresWheels'")
