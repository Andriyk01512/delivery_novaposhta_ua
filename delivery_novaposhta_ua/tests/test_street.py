from unittest.mock import patch

from odoo.exceptions import UserError
from odoo.tests import Form, tagged

from .common import NpOrderCase

CALL = "odoo.addons.delivery_novaposhta_ua.models.np_api_client.NpApiClient.call"

# Address.getStreet answer (Nova Poshta API docs)
STREETS = [
    {"Ref": "st-1", "Description": "Городоцька", "StreetsTypeRef": "Street", "StreetsType": "вул."},
    {"Ref": "st-2", "Description": "Городоцький", "StreetsTypeRef": "Lane", "StreetsType": "пров."},
]


@tagged("post_install", "-at_install")
class TestNpStreet(NpOrderCase):
    """Street search: Address.getStreet by the city of the field, cached on demand per mode."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._np_default_box(cls.box)

    def _streets(self, city=None, carrier=None):
        return self.env["np.street"].with_context(
            np_carrier_id=(carrier or self.carrier).id, np_city_id=(city or self.city).id)

    def test_search_calls_get_street_and_stores(self):
        with patch(CALL, return_value=STREETS) as call:
            res = self._streets().name_search("Город")
        _carrier, model, method, props = call.call_args.args
        self.assertEqual((model, method), ("Address", "getStreet"))
        self.assertEqual(props, {"CityRef": "city-1", "FindByString": "Город", "Page": "1", "Limit": "20"})
        self.assertEqual([name for _id, name in res], ["вул. Городоцька", "пров. Городоцький"])
        street = self.env["np.street"].search([("ref", "=", "st-1")])
        self.assertEqual((street.name, street.street_type, street.city_id, street.prod_environment),
                         ("Городоцька", "вул.", self.city, False))
        with patch(CALL, return_value=STREETS):
            self._streets().name_search("Городоцька")
        self.assertEqual(self.env["np.street"].search_count([("ref", "in", ["st-1", "st-2"])]), 2)

    def test_short_text_or_no_city_does_not_call_api(self):
        with patch(CALL, return_value=STREETS) as call:
            self._streets().name_search("Г")
            self._streets().name_search("")
            self.env["np.street"].with_context(np_carrier_id=self.carrier.id).name_search("Город")
        call.assert_not_called()

    def test_nothing_found_is_not_an_error(self):
        """The emulator has no streets (emulator probes): an empty answer, an empty list."""
        with patch(CALL, return_value=[]):
            self.assertEqual(self._streets().name_search("Хрещатик"), [])
            self.assertEqual(self._streets().web_name_search("Хрещатик", {"display_name": {}}), [])

    def test_api_down_shows_cache_of_this_city_only(self):
        other_city = self.env["np.city"].create({"ref": "city-2", "name": "Київ"})
        with patch(CALL, return_value=STREETS):
            self._streets().name_search("Город")
        with patch(CALL, return_value=[{"Ref": "st-9", "Description": "Городецького", "StreetsType": "вул."}]):
            self._streets(other_city).name_search("Город")
        with patch(CALL, side_effect=UserError("down")):
            res = self._streets().name_search("Город")
        self.assertEqual({name for _id, name in res}, {"вул. Городоцька", "пров. Городоцький"})

    def test_test_and_prod_caches_are_separate(self):
        prod = self.carrier.copy({"name": "NP prod", "prod_environment": True, "np_api_key_prod": "p"})
        prod_city = self.env["np.city"].create({"ref": "city-1", "name": "Львів", "prod_environment": True})
        with patch(CALL, return_value=STREETS):
            self._streets().name_search("Город")
            self._streets(prod_city, prod).name_search("Город")
        rows = self.env["np.street"].search([("ref", "=", "st-1")])
        self.assertEqual(sorted(rows.mapped("prod_environment")), [False, True])
        self.assertEqual(rows.filtered("prod_environment").city_id, prod_city)

    def test_city_deleted_deletes_its_streets(self):
        city = self.env["np.city"].create({"ref": "city-3", "name": "Стрий"})
        with patch(CALL, return_value=STREETS):
            self._streets(city).name_search("Город")
        city.unlink()
        self.assertFalse(self.env["np.street"].search([("ref", "in", ["st-1", "st-2"])]))

    # ---- the "Add shipping method" window ----

    def _street(self, city=None, ref="st-1", name="Городоцька"):
        return self.env["np.street"].create({"ref": ref, "name": name, "street_type": "вул.",
                                             "city_id": (city or self.city).id})

    def _form(self, order):
        form = Form(self.env["choose.delivery.carrier"].with_context(
            default_order_id=order.id, default_carrier_id=self.carrier.id))
        form.np_city_id = self.city
        form.np_recipient_last_name = "Шевченко"
        form.np_recipient_first_name = "Тарас"
        form.np_recipient_phone = "0671234567"
        form.np_delivery_kind = "address"
        return form

    def test_window_saves_street_house_flat_comment(self):
        order = self._order()
        form = self._form(order)
        form.np_street_id = self._street()
        form.np_house = "10"
        form.np_flat = "5"
        form.np_address_note = "3 поверх, домофон 12"
        form.save().button_confirm()
        self.assertEqual((order.np_street_id.ref, order.np_house, order.np_flat, order.np_address_note),
                         ("st-1", "10", "5", "3 поверх, домофон 12"))
        self.assertFalse(order.np_warehouse_id)

    def test_city_change_clears_street(self):
        form = self._form(self._order())
        form.np_street_id = self._street()
        form.np_city_id = self.env["np.city"].create({"ref": "city-2", "name": "Київ"})
        self.assertFalse(form.np_street_id)

    def test_branch_kind_drops_street_and_comment(self):
        order = self._order()
        form = self._form(order)
        form.np_street_id = self._street()
        form.np_house = "10"
        form.np_address_note = "домофон"
        form.np_delivery_kind = "warehouse"
        form.np_warehouse_id = self.branch
        form.save().button_confirm()
        self.assertEqual(order.np_warehouse_id, self.branch)
        self.assertFalse(order.np_street_id or order.np_house or order.np_address_note)
