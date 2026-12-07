from odoo.tests import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestNovaPoshtaCarrier(TransactionCase):
    def test_create_carrier(self):
        product = self.env["product.product"].create({"name": "NP delivery", "type": "service"})
        carrier = self.env["delivery.carrier"].create({
            "name": "Nova Poshta", "delivery_type": "novaposhta", "product_id": product.id,
        })
        self.assertEqual(carrier.delivery_type, "novaposhta")
        self.assertFalse(carrier.prod_environment)
        self.assertEqual(carrier.np_payer_type, "Recipient")
        self.assertEqual(carrier.np_backward_payer_type, "Recipient")
        self.assertIsNone(carrier.novaposhta_cancel_shipment(self.env["stock.picking"]))
        self.assertIsNone(carrier.novaposhta_get_tracking_link(self.env["stock.picking"]))
