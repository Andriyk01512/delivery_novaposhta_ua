"""Branch search (19.0.1.60.0): the freshness of the cache is of the request (city, class, text), a partially
filled cache never hides a branch, a number finds the exact branch, every page and every type of the class is
asked, parcel lockers the same way, 'To many requests' still pauses. Nova Poshta is mocked."""
from datetime import timedelta
from unittest.mock import patch

from odoo import fields
from odoo.tests import TransactionCase, tagged

from ..models import np_directory
from ..models.np_api_client import NpApiError
from ..models.np_directory import branch_number, normalize_query

CALL = "odoo.addons.delivery_novaposhta_ua.models.np_api_client.NpApiClient.call"
TYPES = [
    {"Ref": "t-post", "Description": "Поштове відділення"},
    {"Ref": "t-30", "Description": "Поштове відділення з обмеженнями (до 30 кг)"},
    {"Ref": "t-cargo", "Description": "Вантажне відділення"},
    {"Ref": "t-locker", "Description": "Поштомат"},
]


def _branch(number, type_ref="t-post", name=None):
    return {"Ref": "wh-%s" % number, "Number": str(number), "TypeOfWarehouse": type_ref,
            "Description": name or "Відділення №%s: вул. Тестова, %s" % (number, number)}


def _locker(number):
    return {"Ref": "pm-%s" % number, "Number": str(number), "TypeOfWarehouse": "t-locker",
            "Description": "Поштомат №%s: вул. Тестова, %s" % (number, number)}


class FakeWarehouses:
    """getWarehouses of an invented city: 120 branches of three types and 60 parcel lockers. FindByString is
    a substring of the name, WarehouseId the exact number, TypeOfWarehouseRef the type; Page / Limit cut it."""

    def __init__(self):
        self.rows = ([_branch(n, "t-cargo" if n <= 30 else "t-30" if n > 100 else "t-post") for n in range(1, 121)]
                     + [_locker(n) for n in range(5001, 5061)])
        self.calls = []

    def __call__(self, carrier, model, method, props=None):
        props = dict(props or {})
        self.calls.append(props)
        if method == "getWarehouseTypes":
            return TYPES
        rows = self.rows
        if props.get("TypeOfWarehouseRef"):
            rows = [r for r in rows if r["TypeOfWarehouse"] == props["TypeOfWarehouseRef"]]
        if props.get("WarehouseId"):
            rows = [r for r in rows if r["Number"] == props["WarehouseId"]]
        if props.get("FindByString"):
            rows = [r for r in rows if props["FindByString"].casefold() in r["Description"].casefold()]
        limit, page = int(props.get("Limit") or 50), int(props.get("Page") or 1)
        return rows[(page - 1) * limit:page * limit]

    def warehouse_calls(self):
        return [c for c in self.calls if "CityRef" in c]


@tagged("post_install", "-at_install")
class TestBranchSearch(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        product = cls.env["product.product"].create({"name": "NP delivery", "type": "service"})
        cls.carrier = cls.env["delivery.carrier"].create({
            "name": "Nova Poshta", "delivery_type": "novaposhta", "product_id": product.id,
            "np_api_key_test": "test-key-1"})
        cls.city = cls.env["np.city"].create({"name": "Тестове місто", "ref": "city-t"})

    def setUp(self):
        super().setUp()
        np_directory._paused_until.clear()
        self.addCleanup(np_directory._paused_until.clear)
        self.np = FakeWarehouses()

    def _wh(self, kind="branch", **ctx):
        return self.env["np.warehouse"].with_context(
            np_carrier_id=self.carrier.id, np_city_id=self.city.id, np_warehouse_kind=kind, **ctx)

    def _search(self, text, kind="branch", **ctx):
        with patch(CALL, side_effect=self.np):
            return [name for _i, name in self._wh(kind, **ctx).name_search(text)]

    # ---- helpers ----
    def test_number_and_text_helpers(self):
        for text in ("84", "№84", "№ 84", "Відділення 84", "відділення №84", " Поштомат №84 "):
            self.assertEqual(branch_number(text), "84", text)
        for text in ("Відділення", "84а", "вул. 84", "", False):
            self.assertFalse(branch_number(text), text)
        self.assertEqual(normalize_query("  Відділення   №8 "), "відділення №8")

    # ---- the bug: a partially filled cache ----
    def test_partial_cache_does_not_hide_the_branch(self):
        """The cache holds a fresh first page only (as 19.0.1.59.0 left it after 'Ві'): a text and a number
        that match those rows still ask NP and find №84."""
        with patch(CALL, side_effect=self.np):
            self.env["np.warehouse.type"]._np_upsert(self.carrier, TYPES)
            self._wh()._np_upsert(self.carrier, self.np.rows[:50])
        self.assertFalse(self.env["np.warehouse"].search([("number", "=", "84")]))
        found = self._search("Відділення")
        self.assertIn("Відділення №84: вул. Тестова, 84", found)
        self.assertTrue(self.np.warehouse_calls())
        self.env["np.warehouse"].search([("number", "=", "84")]).unlink()
        self.assertEqual(self._search("Відділення №84")[0], "Відділення №84: вул. Тестова, 84")

    def test_text_search_reads_every_page(self):
        self._search("Відділення")
        pages = [c["Page"] for c in self.np.warehouse_calls() if c.get("TypeOfWarehouseRef") == "t-post"]
        self.assertEqual(pages, ["1", "2"])   # 70 branches of this type: a full page, then a short one
        self.assertEqual(self.env["np.warehouse"].search_count([("city_id", "=", self.city.id)]), 120)

    def test_number_finds_the_exact_branch(self):
        for text in ("84", "№84", "Відділення 84"):
            with self.subTest(text=text):
                self.assertEqual(self._search(text)[0], "Відділення №84: вул. Тестова, 84")
        asked = [c for c in self.np.warehouse_calls() if c.get("WarehouseId")]
        self.assertTrue(asked)
        self.assertTrue(all(c["WarehouseId"] == "84" and "FindByString" not in c for c in asked))

    def test_number_in_a_fresh_cache_is_not_asked_again(self):
        self._search("№84")
        before = len(self.np.warehouse_calls())
        self.assertEqual(self._search("Відділення 84")[0], "Відділення №84: вул. Тестова, 84")
        self.assertEqual(len(self.np.warehouse_calls()), before)
        # an old one is asked again
        self.env["np.warehouse"].search([("number", "=", "84")]).fetched_date = \
            fields.Datetime.now() - timedelta(days=2)
        self._search("84")
        self.assertGreater(len(self.np.warehouse_calls()), before)

    def test_number_missing_in_the_cache_goes_to_np(self):
        self._search("")   # the whole city of the class is loaded
        self.np.rows.append(_branch(121, "t-30"))   # a new branch opened after that
        before = len(self.np.warehouse_calls())
        self.assertEqual(self._search("121")[0], "Відділення №121: вул. Тестова, 121")
        self.assertGreater(len(self.np.warehouse_calls()), before)

    def test_two_searches_in_a_row_and_a_fresh_request_is_not_repeated(self):
        self._search("Тестова, 8")
        first = len(self.np.warehouse_calls())
        self._search("Тестова, 84")             # another text: asked
        second = len(self.np.warehouse_calls())
        self.assertGreater(second, first)
        self._search("тестова,  84 ")           # the same request (normalized): not asked
        self._search("Тестова, 8")
        self.assertEqual(len(self.np.warehouse_calls()), second)
        # older than a day: asked again
        self.env["np.directory.query"].sudo().search([]).fetched_date = fields.Datetime.now() - timedelta(days=2)
        self._search("Тестова, 8")
        self.assertGreater(len(self.np.warehouse_calls()), second)

    def test_whole_city_loaded_covers_any_text(self):
        self._search("")
        before = len(self.np.warehouse_calls())
        self.assertIn("Відділення №84: вул. Тестова, 84", self._search("Тестова, 84"))
        self.assertEqual(len(self.np.warehouse_calls()), before)

    def test_every_type_of_the_class_is_asked(self):
        """Branches up to 30 kg and cargo branches are branches: asked and shown, parcel lockers are not."""
        self._search("Відділення")
        types = {c.get("TypeOfWarehouseRef") for c in self.np.warehouse_calls()}
        self.assertEqual(types, {"t-post", "t-30", "t-cargo"})
        found = self._search("Відділення №110")   # a branch up to 30 kg
        self.assertEqual(found[0], "Відділення №110: вул. Тестова, 110")

    def test_parcel_lockers_for_the_sender_and_the_recipient(self):
        for ctx in ({}, {"np_warehouse_sending": True}):
            with self.subTest(ctx=ctx):
                self.assertEqual(self._search("5042", "postomat", **ctx)[0], "Поштомат №5042: вул. Тестова, 5042")
                found = self._search("Поштомат", "postomat", **ctx)
                self.assertEqual(len(found), 60)
                self.assertTrue(all(n.startswith("Поштомат") for n in found))
        self.assertEqual({c.get("TypeOfWarehouseRef") for c in self.np.warehouse_calls()}, {"t-locker"})

    def test_the_class_is_part_of_the_request(self):
        self._search("Тестова", "branch")
        before = len(self.np.warehouse_calls())
        self._search("Тестова", "postomat")   # the same text for parcel lockers: asked
        self.assertGreater(len(self.np.warehouse_calls()), before)

    def test_a_failed_page_is_not_remembered(self):
        def flaky(carrier, model, method, props=None):
            if (props or {}).get("Page") == "2":
                raise NpApiError("Nova Poshta: timeout")
            return self.np(carrier, model, method, props)
        with patch(CALL, side_effect=flaky):
            self._wh().name_search("Відділення")
        self.assertFalse(self.env["np.directory.query"].sudo().search([("query", "=", "відділення")]))
        before = len(self.np.warehouse_calls())
        self._search("Відділення")   # asked again
        self.assertGreater(len(self.np.warehouse_calls()), before)

    def test_too_many_requests_pause_stays(self):
        error = NpApiError("Nova Poshta error (Address.getWarehouses): To many requests", np_text="To many requests")
        self._search("Тестова, 8")   # the types are loaded; №8 and №80-89 are cached
        with patch(CALL, side_effect=error) as call, \
                patch.object(type(self.env.user), "_bus_send", autospec=True):
            self._wh().name_search("Тестова, 7")
            res = self._wh().name_search("Відділення №85")   # paused: the cache only
        self.assertEqual(call.call_count, 1)
        self.assertEqual(res[0][1], "Відділення №85: вул. Тестова, 85")   # cached by 'Тестова, 8'
        self.assertFalse(self.env["np.directory.query"].sudo().search([("query", "=", "тестова, 7")]))

    def test_number_when_np_ignores_warehouse_id(self):
        """WarehouseId is not checked on the live API: when the answer has no such number, the number is asked
        as a text (FindByString) too."""
        fake = self.np

        def ignoring(carrier, model, method, props=None):
            props = dict(props or {})
            props.pop("WarehouseId", None)
            fake.calls.append({"ignored": True})
            return fake(carrier, model, method, props)
        with patch(CALL, side_effect=ignoring):
            res = self._wh().name_search("Відділення 84")
        self.assertEqual(res[0][1], "Відділення №84: вул. Тестова, 84")
        self.assertIn("84", [c.get("FindByString") for c in self.np.warehouse_calls()])
