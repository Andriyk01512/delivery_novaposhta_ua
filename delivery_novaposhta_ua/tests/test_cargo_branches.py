"""Cargo branches are found (19.0.1.50.1): the live branch types (names as in np_dev, Refs made up) are classed
branch / parcel locker, the field "Branch" asks NP for every branch type, the whole city comes page by page,
a cargo branch says so in its name, a failed request keeps the cache, and the migration fixes loaded data."""
from unittest.mock import patch

from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged

from ..models import np_directory
from .test_directory import CALL

# Names of Address.getWarehouseTypes of the live API (as cached in np_dev 15.11.2026); the Refs are made up.
LIVE_TYPES = [
    {"Ref": "t-post", "Description": "Поштове(ий)"},
    {"Ref": "t-cargo", "Description": "Вантажне(ий)"},
    {"Ref": "t-limited", "Description": "Поштове відділення з обмеженнями"},
    {"Ref": "t-locker", "Description": "Поштомат"},
    {"Ref": "t-locker-pb", "Description": "Поштомат ПриватБанку"},
]
CARGO_2 = {"Ref": "w-2", "Number": "2", "Description": "Відділення №2: вул. Геологів, 1",
           "TypeOfWarehouse": "t-cargo", "TotalMaxWeightAllowed": "1100", "PlaceMaxWeightAllowed": "0"}
CARGO_21 = {"Ref": "w-21", "Number": "21", "Description": "Відділення №21 (до 200 кг): вул. Пасічна, 93Б",
            "TypeOfWarehouse": "t-cargo", "TotalMaxWeightAllowed": "200"}
POST_5 = {"Ref": "w-5", "Number": "5", "Description": "Відділення №5: вул. Городоцька, 100",
          "TypeOfWarehouse": "t-post", "TotalMaxWeightAllowed": "30"}


@tagged("post_install", "-at_install")
class TestNpCargoBranches(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        product = cls.env["product.product"].create({"name": "NP delivery", "type": "service"})
        cls.carrier = cls.env["delivery.carrier"].create({
            "name": "Nova Poshta", "delivery_type": "novaposhta", "product_id": product.id,
            "np_api_key_test": "k"})
        cls.city = cls.env["np.city"].create({"name": "Хмельницький", "ref": "city-km"})
        cls.Type = cls.env["np.warehouse.type"]
        cls.Type._np_upsert(cls.carrier, LIVE_TYPES)

    def _branches(self, answer, name=""):
        """The dropdown of the field "Branch" (class branch) with the API answering by `answer`."""
        calls = []

        def call(carrier, model, method, props=None):
            calls.append(dict(props or {}))
            result = answer(props or {})
            if isinstance(result, Exception):
                raise result
            return result
        wh = self.env["np.warehouse"].with_context(
            np_carrier_id=self.carrier.id, np_city_id=self.city.id, np_warehouse_kind="branch")
        with patch(CALL, side_effect=call):
            res = wh.name_search(name)
        return [n for _i, n in res], calls

    @staticmethod
    def _by_type(pages):
        """answer: {type Ref: [page 1, page 2, ...]}; pages after the last are empty."""
        def answer(props):
            got = pages.get(props.get("TypeOfWarehouseRef"), [])
            page = int(props.get("Page") or 1)
            return got[page - 1] if page <= len(got) else []
        return answer

    def test_live_types_are_classed(self):
        kinds = {t.ref: (t.kind, t.is_cargo) for t in self.Type.search([("ref", "like", "t-")])}
        self.assertEqual(kinds, {
            "t-post": ("branch", False), "t-cargo": ("branch", True), "t-limited": ("branch", False),
            "t-locker": ("postomat", False), "t-locker-pb": ("postomat", False)})

    def test_branch_field_asks_for_every_branch_type_and_shows_the_cargo_branch(self):
        names, calls = self._branches(self._by_type({"t-cargo": [[CARGO_2, CARGO_21]], "t-post": [[POST_5]]}))
        self.assertEqual({c["TypeOfWarehouseRef"] for c in calls}, {"t-post", "t-cargo", "t-limited"})
        self.assertIn("Відділення №2 (cargo, up to 1100 kg): вул. Геологів, 1", names)
        self.assertIn("Відділення №21 (cargo, до 200 кг): вул. Пасічна, 93Б", names)
        self.assertIn("Відділення №5: вул. Городоцька, 100", names)

    def test_text_search_is_a_short_page_per_type(self):
        _names, calls = self._branches(self._by_type({"t-cargo": [[CARGO_2]]}), name="Геологів")
        self.assertEqual(len(calls), 3)   # one short page per type
        self.assertTrue(all(c["Limit"] == "50" and c["Page"] == "1" and c["FindByString"] == "Геологів"
                            for c in calls))

    def test_number_search_asks_warehouse_id_per_type(self):
        names, calls = self._branches(self._by_type({"t-cargo": [[CARGO_2]]}), name="№2")
        self.assertEqual(len(calls), 3)   # the number came: no text request
        self.assertTrue(all(c["WarehouseId"] == "2" and "FindByString" not in c for c in calls))
        self.assertTrue(names[0].startswith("Відділення №2"))

    def test_whole_city_comes_page_by_page_until_a_short_page(self):
        pages = [[dict(POST_5, Ref="p-%s" % n, Number=str(n)) for n in range(1, 3)],
                 [dict(POST_5, Ref="p-3", Number="3")]]
        with patch.object(np_directory, "WAREHOUSE_PAGE_LIMIT", 2):   # pages of 2 instead of 500
            _names, calls = self._branches(self._by_type({"t-post": pages}))
        post = [c for c in calls if c["TypeOfWarehouseRef"] == "t-post"]
        self.assertEqual([(c["Page"], c["Limit"]) for c in post], [("1", "2"), ("2", "2")])
        self.assertEqual(self.env["np.warehouse"].search_count([("ref", "in", ["p-1", "p-2", "p-3"])]), 3)

    def test_an_api_ignoring_page_does_not_loop(self):
        with patch.object(np_directory, "WAREHOUSE_PAGE_LIMIT", 1):   # page 1 is full, page 2 brings it again
            _names, calls = self._branches(
                lambda props: [POST_5] if props.get("TypeOfWarehouseRef") == "t-post" else [])
        self.assertEqual(len([c for c in calls if c["TypeOfWarehouseRef"] == "t-post"]), 2)

    def test_a_failed_later_page_keeps_what_came(self):
        def answer(props):
            if props.get("TypeOfWarehouseRef") == "t-post":
                return [POST_5] if props.get("Page") == "1" else UserError("Nova Poshta: timeout")
            return [CARGO_2] if props.get("TypeOfWarehouseRef") == "t-cargo" and props.get("Page") == "1" else []
        names, _calls = self._branches(answer)
        self.assertIn("Відділення №5: вул. Городоцька, 100", names)
        self.assertIn("Відділення №2 (cargo, up to 1100 kg): вул. Геологів, 1", names)

    def test_a_failed_first_request_shows_the_cache_and_removes_nothing(self):
        self._branches(self._by_type({"t-cargo": [[CARGO_2]]}))
        self.env["np.warehouse"].search([("ref", "=", "w-2")]).fetched_date = "2000-01-01 00:00:00"
        names, _calls = self._branches(lambda props: UserError("Nova Poshta: timeout"))
        self.assertEqual(names, ["Відділення №2 (cargo, up to 1100 kg): вул. Геологів, 1"])
