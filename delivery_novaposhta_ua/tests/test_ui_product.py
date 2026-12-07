"""Product form, tab 'Inventory', block 'Nova Poshta' (frontend step 4): two columns, dimensions with the
volume in one line, the zone 'Hints' (what goes to the waybill, weight 0)."""
from lxml import etree

from odoo.tests import Form, TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestNpProductForm(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        arch = cls.env["product.template"].get_view(cls.env.ref("product.product_template_form_view").id)["arch"]
        cls.root = etree.fromstring(arch)
        cls.block = cls.root.xpath("//group[@name='np_product']")[0]
        cls.hints = cls.root.xpath("//div[@name='np_product_hints']")[0]

    def test_two_columns(self):
        left = self.block.xpath("./group[@name='np_product_left']")[0]
        right = self.block.xpath("./group[@name='np_product_right']")[0]
        self.assertEqual({f.get("name") for f in left.iter("field")},
                         {"np_item_length_cm", "np_item_width_cm", "np_item_height_cm", "np_item_volume_m3",
                          "np_description", "np_cargo_type", "np_tires_wheels_id"})
        self.assertEqual({f.get("name") for f in right.iter("field")},
                         {"np_default_package_id", "np_pack_separately"})
        hint = right.xpath(".//div[@name='np_pack_separately_hint']")[0]
        self.assertEqual(hint.getparent().get("name"), "np_pack_separately_block")   # under the checkbox

    def test_dimensions_and_volume_in_one_line(self):
        dims = self.block.xpath(".//div[@name='np_item_dims']")[0]
        self.assertEqual([f.get("name") for f in dims.iter("field")],
                         ["np_item_length_cm", "np_item_width_cm", "np_item_height_cm", "np_item_volume_m3"])
        # narrow inputs (standard o_input_6ch of Odoo): the line fits without wrapping
        for name in ("np_item_length_cm", "np_item_width_cm", "np_item_height_cm"):
            classes = dims.xpath("./field[@name='%s']" % name)[0].get("class").split()
            self.assertIn("oe_inline", classes, name)
            self.assertIn("o_input_6ch", classes, name)
        # no separate row of the volume
        self.assertFalse(self.block.xpath("./group/field[@name='np_item_volume_m3']"))

    def test_hints_below_the_block(self):
        self.assertEqual(self.hints.getparent(), self.block.getparent())
        preview = self.hints.xpath("./div[@name='np_description_preview']")[0]
        self.assertIn("alert-info", preview.get("class"))
        self.assertFalse(self.block.xpath(".//field[@name='np_description_preview']"))
        weight = self.hints.xpath("./div[@name='np_weight_zero']")[0]
        self.assertIn("alert-warning", weight.get("class"))
        self.assertEqual(weight.get("invisible"), "weight or product_variant_count > 1 or type != 'consu'")

    def test_weight_warning_condition(self):
        form = Form(self.env["product.template"])
        form.name = "Чашка"
        form.type = "consu"
        self.assertFalse(form.weight)            # weight 0: the warning is shown (condition above is false)
        form.weight = 0.3
        product = form.save()
        self.assertTrue(product.weight)
        self.assertEqual(product.product_variant_count, 1)

    def test_logistics_volume_untouched(self):
        # the standard 'Volume' of 'Logistics' stays where the core has it
        self.assertTrue(self.root.xpath("//field[@name='volume'][not(ancestor::group[@name='np_product'])]"))

    def test_preview_from_category_without_warning(self):
        """The source of the description may be a category record: it is never compared with a text
        (Odoo 19 warned 'unsupported operand type(s) for ==' at install)."""
        import warnings
        category = self.env["product.category"].create({"name": "Чашки", "np_description": "Чашка"})
        product = self.env["product.template"].create({"name": "Чашка 300 мл", "categ_id": category.id})
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            product.invalidate_recordset(["np_description_preview"])
            preview = product.np_description_preview
        self.assertIn("from the category", preview)
        self.assertFalse([w for w in caught if "unsupported operand" in str(w.message)])
