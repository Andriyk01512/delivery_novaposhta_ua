from odoo.exceptions import ValidationError
from odoo.tests import tagged

from .common import NpOrderCase


@tagged("post_install", "-at_install")
class TestNpSaleOrder(NpOrderCase):

    def test_goods_weight_uses_min_weight(self):
        order = self._order()
        # 2 x 2.0 kg + 3 x (no weight -> 0.1 kg minimum)
        self.assertAlmostEqual(order._np_goods_weight(self.carrier), 4.3)

    def test_phone_normalized_and_checked(self):
        order = self._order()
        order.np_recipient_phone = "067 123 45 67"
        self.assertEqual(order.np_recipient_phone, "+380671234567")
        with self.assertRaises(ValidationError):
            order.np_recipient_phone = "12345"

    def test_missing_fields_depend_on_kind(self):
        order = self._order()
        order.write({
            "np_delivery_kind": "warehouse", "np_city_id": self.city.id,
            "np_recipient_last_name": "Шевченко", "np_recipient_first_name": "Тарас",
            "np_recipient_phone": "+380671234567",
        })
        self.assertEqual(len(order._np_missing_fields()), 1)  # branch
        order.np_warehouse_id = self.branch
        self.assertFalse(order._np_missing_fields())
        order.np_delivery_kind = "address"
        self.assertEqual(len(order._np_missing_fields()), 2)  # street, house
        order.write({"np_house": "1"})
        self.assertEqual(len(order._np_missing_fields()), 1)  # street
        order.np_street_id = self.env["np.street"].create(
            {"ref": "st-1", "name": "Городоцька", "city_id": self.city.id})
        self.assertFalse(order._np_missing_fields())

    def test_weight_warning(self):
        order = self._order()
        order.write({"np_delivery_kind": "warehouse", "np_warehouse_id": self.branch.id,
                     "np_total_weight": 4.0})
        self.assertFalse(order._np_weight_warning())
        order.np_total_weight = 6.0  # above 5 kg per place
        self.assertTrue(order._np_weight_warning())
        order.np_delivery_kind = "address"
        self.assertFalse(order._np_weight_warning())

    def test_copy_has_no_recipient_and_address(self):
        """A duplicate does not carry the recipient and the address (it takes the customer's saved ones)."""
        order = self._order()
        order.write({"np_delivery_kind": "warehouse", "np_city_id": self.city.id,
                     "np_warehouse_id": self.branch.id, "np_recipient_last_name": "Коваль",
                     "np_recipient_first_name": "Ірина", "np_recipient_middle_name": "Петрівна",
                     "np_recipient_phone": "+380501112233", "np_cargo_type": "Parcel"})
        copy = order.copy()
        for name in ("np_delivery_kind", "np_city_id", "np_warehouse_id", "np_street_id",
                     "np_house", "np_flat", "np_address_note", "np_recipient_last_name", "np_recipient_first_name",
                     "np_recipient_middle_name", "np_recipient_phone"):
            self.assertFalse(copy[name], name)
        self.assertFalse(copy._np_has_data())
