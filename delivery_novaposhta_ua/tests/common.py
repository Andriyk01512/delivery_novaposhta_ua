from odoo.tests import TransactionCase


class NpOrderCase(TransactionCase):
    """Carrier, customer, products and an order for Nova Poshta order tests."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env["ir.config_parameter"].sudo().set_param("product.volume_in_cubic_feet", "0")
        ship = cls.env["product.product"].create({"name": "NP delivery", "type": "service"})
        cls.carrier = cls.env["delivery.carrier"].create({
            "name": "Nova Poshta", "delivery_type": "novaposhta", "product_id": ship.id,
            "np_api_key_test": "k", "np_min_weight": 0.1,
        })
        fixed_product = cls.env["product.product"].create({"name": "Fixed delivery", "type": "service"})
        cls.fixed_carrier = cls.env["delivery.carrier"].create({
            "name": "Fixed", "delivery_type": "fixed", "product_id": fixed_product.id, "fixed_price": 50,
        })
        cls.partner = cls.env["res.partner"].create({"name": "Шевченко Тарас Григорович", "phone": "067 123 45 67"})
        cls.heavy = cls.env["product.product"].create(
            {"name": "Heavy", "type": "consu", "weight": 2.0, "list_price": 300})
        cls.light = cls.env["product.product"].create(
            {"name": "No weight", "type": "consu", "weight": 0.0, "list_price": 100})
        cls.box = cls.env["stock.package.type"].create({
            "name": "Box 30x20x10", "packaging_length": 300, "width": 200, "height": 100,
            "base_weight": 0.3,
        })
        cls.city = cls.env["np.city"].create({"ref": "city-1", "name": "Львів"})
        cls.branch = cls.env["np.warehouse"].create({
            "ref": "wh-1", "name": "Відділення №1", "city_id": cls.city.id,
            "max_weight_total": 30, "max_weight_place": 5,
        })
        # A street of the NP directory (Address.getStreet) for deliveries to an address
        cls.street = cls.env["np.street"].create({
            "ref": "st-sh", "name": "Шевченка", "street_type": "вул.", "city_id": cls.city.id})

    @classmethod
    def _np_default_box(cls, box, products=None):
        """The window of these tests opens with `box`: the goods get small dimensions (5 cm cubes) and
        `box` as the box of the product, so the automatic packing takes it whatever other boxes exist."""
        for product in products or (cls.heavy | cls.light):
            product.product_tmpl_id.write({
                "np_default_package_id": box.id,
                "np_item_length_cm": 5, "np_item_width_cm": 5, "np_item_height_cm": 5})

    def _order(self, partner=None):
        return self.env["sale.order"].create({
            "partner_id": (partner or self.partner).id,
            "order_line": [
                (0, 0, {"product_id": self.heavy.id, "product_uom_qty": 2}),
                (0, 0, {"product_id": self.light.id, "product_uom_qty": 3}),
            ],
        })
