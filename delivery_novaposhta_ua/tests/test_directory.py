from datetime import timedelta
from unittest.mock import patch

from odoo import fields
from odoo.exceptions import UserError
from odoo.service.model import call_kw
from odoo.tests import TransactionCase, tagged

CALL = "odoo.addons.delivery_novaposhta_ua.models.np_api_client.NpApiClient.call"

CITIES = [
    {"Ref": "city-1", "Description": "Львів", "AreaDescription": "Львівська"},
    {"Ref": "city-2", "Description": "Львівка", "AreaDescription": "Інша"},
]
WAREHOUSES = [
    {"Ref": "wh-1", "Description": "Відділення №1", "Number": "1", "TypeOfWarehouse": "Branch",
     "TotalMaxWeightAllowed": "1000", "PlaceMaxWeightAllowed": "30",
     "SendingLimitationsOnDimensions": {"Width": 170, "Height": 170, "Length": 300},
     "ReceivingLimitationsOnDimensions": {"Width": 170, "Height": 170, "Length": 300}},
    {"Ref": "wh-2", "Description": "Відділення №2", "Number": "2", "TypeOfWarehouse": "Branch",
     "TotalMaxWeightAllowed": "0", "PlaceMaxWeightAllowed": "0"},
]


@tagged("post_install", "-at_install")
class TestNpDirectory(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        product = cls.env["product.product"].create({"name": "NP delivery", "type": "service"})
        cls.carrier = cls.env["delivery.carrier"].create({
            "name": "Nova Poshta", "delivery_type": "novaposhta", "product_id": product.id,
            "np_api_key_test": "k",
        })
        cls.City = cls.env["np.city"].with_context(np_carrier_id=cls.carrier.id)
        # Types are cached, so a branch search does not ask NP for them (see the type tests)
        cls.type_branch = cls.env["np.warehouse.type"].create(
            {"ref": "t-branch", "name": "Поштове відділення"})

    def _warehouses(self, city):
        return self.env["np.warehouse"].with_context(np_carrier_id=self.carrier.id, np_city_id=city.id)

    def test_city_search_stores_and_does_not_duplicate(self):
        with patch(CALL, return_value=CITIES) as call:
            res = self.City.name_search("Льв")
        self.assertEqual(call.call_args[0][1:3], ("Address", "getCities"))
        self.assertEqual(call.call_args[0][3]["FindByString"], "Льв")
        self.assertEqual(len(res), 2)
        self.assertIn("Львів (Львівська)", [n for _i, n in res])
        with patch(CALL, return_value=CITIES):
            self.City.name_search("Льв")
            self.City.name_search("Львів")
        self.assertEqual(self.env["np.city"].search_count([("ref", "in", ["city-1", "city-2"])]), 2)

    def test_city_changed_name_is_updated(self):
        with patch(CALL, return_value=CITIES):
            self.City.name_search("Льв")
        renamed = [dict(CITIES[0], Description="Львів-new")] 
        with patch(CALL, return_value=renamed):
            self.City.name_search("Льв")
        self.assertEqual(self.env["np.city"].search([("ref", "=", "city-1")]).name, "Львів-new")

    def test_short_text_does_not_call_api(self):
        with patch(CALL, return_value=CITIES) as call:
            self.City.name_search("Л")
        call.assert_not_called()

    def test_no_carrier_at_all_does_not_call_api(self):
        self.carrier.np_api_key_test = False
        with patch(CALL, return_value=CITIES) as call:
            self.env["np.city"].name_search("Львів")
        call.assert_not_called()

    def test_api_down_shows_cache(self):
        with patch(CALL, return_value=CITIES):
            self.City.name_search("Льв")
        with patch(CALL, side_effect=UserError("down")):
            res = self.City.name_search("Львів")
            web = self.City.web_name_search("Львів", {"display_name": {}})
        self.assertEqual({i for i, _n in res}, set(self.env["np.city"].search([("ref", "in", ["city-1", "city-2"])]).ids))
        self.assertEqual(len(web), 2)

    def test_test_and_prod_caches_are_separate(self):
        with patch(CALL, return_value=CITIES):
            self.City.name_search("Льв")
            self.carrier.prod_environment = True
            self.City.name_search("Льв")
        self.assertEqual(self.env["np.city"].search_count([("ref", "=", "city-1")]), 2)

    def test_warehouses_saved_with_limits(self):
        city = self.env["np.city"].create({"name": "Львів", "ref": "city-1"})
        with patch(CALL, return_value=WAREHOUSES) as call:
            res = self._warehouses(city).name_search("")
        props = call.call_args[0][3]
        self.assertEqual(call.call_args[0][1:3], ("Address", "getWarehouses"))
        self.assertEqual(props["CityRef"], "city-1")
        self.assertNotIn("FindByString", props)
        self.assertEqual(len(res), 2)
        wh = self.env["np.warehouse"].search([("ref", "=", "wh-1")])
        self.assertEqual(wh.city_id, city)
        self.assertEqual(wh.max_weight_total, 1000.0)
        self.assertEqual(wh.max_weight_place, 30.0)
        self.assertEqual(wh.type_of_warehouse, "Branch")
        self.assertIn("Width: 170", wh.sending_dimensions)

    def test_warehouse_refresh_only_when_stale(self):
        city = self.env["np.city"].create({"name": "Львів", "ref": "city-1"})
        with patch(CALL, return_value=WAREHOUSES):
            self._warehouses(city).name_search("")
        with patch(CALL, return_value=WAREHOUSES) as call:
            res = self._warehouses(city).name_search("")
        call.assert_not_called()
        self.assertEqual(len(res), 2)
        # the request of the whole city is older than a day (19.0.1.60.0: the request is remembered)
        self.env["np.directory.query"].sudo().search([("city_id", "=", city.id)]).write(
            {"fetched_date": "2000-01-01 00:00:00"})
        with patch(CALL, side_effect=[WAREHOUSES, []]) as call:
            self._warehouses(city).name_search("")
        self.assertEqual(call.call_count, 1)                           # a short page 1 is the last one
        self.assertEqual(self.env["np.warehouse"].search_count([("city_id", "=", city.id)]), 2)

    def test_warehouse_text_search_goes_live_and_no_duplicates(self):
        city = self.env["np.city"].create({"name": "Львів", "ref": "city-1"})
        with patch(CALL, return_value=WAREHOUSES[:1]) as call:
            self._warehouses(city).name_search("Відд")
            self._warehouses(city).name_search("Відд")   # the same request answered less than a day ago
        self.assertEqual(call.call_count, 1)
        self.assertEqual(call.call_args[0][3]["FindByString"], "Відд")
        self.assertEqual(self.env["np.warehouse"].search_count([("ref", "=", "wh-1")]), 1)

    def test_warehouse_without_city_does_not_call_api(self):
        with patch(CALL, return_value=WAREHOUSES) as call:
            self.env["np.warehouse"].with_context(np_carrier_id=self.carrier.id).name_search("1")
        call.assert_not_called()

    def test_sender_city_and_branch_on_carrier(self):
        city = self.env["np.city"].create({"name": "Львів", "ref": "city-1"})
        wh = self.env["np.warehouse"].create({"name": "B1", "ref": "wh-1", "city_id": city.id})
        self.carrier.write({"np_sender_city_id": city.id, "np_sender_warehouse_id": wh.id})
        self.assertEqual(self.carrier.np_sender_warehouse_id.city_id, self.carrier.np_sender_city_id)

    def _client_search(self, ctx, name="Льві"):
        """The call the Odoo web client makes from a many2one field."""
        return call_kw(self.env["np.city"], "web_name_search", [], {
            "name": name, "specification": {"display_name": {}}, "domain": [],
            "operator": "ilike", "limit": 8, "context": ctx})

    def test_client_call_from_saved_form(self):
        with patch(CALL, return_value=CITIES) as call:
            res = self._client_search({"tz": "Europe/Kyiv", "np_carrier_id": self.carrier.id})
        call.assert_called_once()
        self.assertEqual(len(res), 2)

    def test_client_call_from_new_form_uses_fallback_carrier(self):
        # a new (unsaved) delivery method sends `id = false`
        with patch(CALL, return_value=CITIES) as call:
            res = self._client_search({"np_carrier_id": False})
        call.assert_called_once()
        self.assertEqual(call.call_args[0][0], self.carrier)
        self.assertEqual(len(res), 2)

    def test_client_call_uses_active_id(self):
        with patch(CALL, return_value=CITIES) as call:
            self._client_search({"active_model": "delivery.carrier", "active_id": self.carrier.id})
        self.assertEqual(call.call_args[0][0], self.carrier)

    def test_search_is_logged(self):
        with patch(CALL, return_value=CITIES), self.assertLogs(
                "odoo.addons.delivery_novaposhta_ua.models.np_directory", "INFO") as logs:
            self._client_search({"np_carrier_id": self.carrier.id})
        self.assertTrue(any("live search" in line and "Льві" in line for line in logs.output))

    def test_city_field_has_search_threshold(self):
        # Without it the web client memoizes the empty first search (relational_utils.js `search`)
        # and never sends the typed text, so the live search is never reached.
        view = self.env.ref("delivery_novaposhta_ua.view_delivery_carrier_form_novaposhta")
        self.assertRegex(view.arch_db, r"np_sender_city_id[^>]*search_threshold.{0,3}2")


TYPES = [
    {"Ref": "t-branch", "Description": "Поштове відділення", "DescriptionRu": "Почтовое отделение"},
    {"Ref": "t-locker", "Description": "Поштомат", "DescriptionRu": "Почтомат"},
    {"Ref": "t-cargo", "Description": "Вантажне відділення", "DescriptionRu": "Грузовое отделение"},
    {"Ref": "t-other", "Description": "Склад", "DescriptionRu": "Склад"},
]


@tagged("post_install", "-at_install")
class TestNpWarehouseKind(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        product = cls.env["product.product"].create({"name": "NP delivery", "type": "service"})
        cls.carrier = cls.env["delivery.carrier"].create({
            "name": "Nova Poshta", "delivery_type": "novaposhta", "product_id": product.id,
            "np_api_key_test": "k",
        })
        cls.city = cls.env["np.city"].create({"name": "Львів", "ref": "city-1"})
        cls.Type = cls.env["np.warehouse.type"]

    def setUp(self):
        super().setUp()
        # "types failed to load" is remembered in the registry: do not carry it between tests
        self.env.registry.__dict__.pop("_np_types_failed", None)
        self.addCleanup(self.env.registry.__dict__.pop, "_np_types_failed", None)

    def _search(self, items, name=""):
        wh = self.env["np.warehouse"].with_context(np_carrier_id=self.carrier.id, np_city_id=self.city.id)
        with patch(CALL, return_value=items):
            wh.name_search(name)
        return self.env["np.warehouse"].search([("city_id", "=", self.city.id)])

    def test_type_classes_by_name(self):
        self.Type._np_upsert(self.carrier, TYPES)
        kinds = {t.ref: t.kind for t in self.Type.search([])}
        self.assertEqual(kinds["t-branch"], "branch")
        self.assertEqual(kinds["t-locker"], "postomat")
        self.assertEqual(kinds["t-cargo"], "branch")
        # 19.0.1.50.1: every type that is not a parcel locker is a branch (the live "Поштове(ий)" and
        # "Вантажне(ий)" do not say "відділення")
        self.assertEqual(kinds["t-other"], "branch")

    def test_manual_class_has_priority_and_survives_reload(self):
        self.Type._np_upsert(self.carrier, TYPES)
        other = self.Type.search([("ref", "=", "t-other")])
        other.kind_manual = "other"
        self.assertEqual(other.kind, "other")
        self.Type._np_upsert(self.carrier, TYPES)
        self.assertEqual(other.kind, "other")

    def test_warehouse_class_by_type_from_directory(self):
        self.Type._np_upsert(self.carrier, TYPES)
        whs = self._search([
            {"Ref": "w1", "Description": "Відділення №1", "TypeOfWarehouse": "t-branch"},
            # the name does not say "Поштомат": the type decides
            {"Ref": "w2", "Description": "Нова Пошта №5", "TypeOfWarehouse": "t-locker"},
        ])
        by_ref = {w.ref: w for w in whs}
        self.assertEqual(by_ref["w1"].kind, "branch")
        self.assertEqual(by_ref["w2"].kind, "postomat")
        self.assertEqual(by_ref["w2"].type_id.ref, "t-locker")

    def test_warehouse_class_by_fields_without_type_directory(self):
        # Emulator: TypeOfWarehouse is a word, there is no directory of types
        whs = self._search_with_failing_types([
            {"Ref": "w1", "Description": "Відділення №1", "TypeOfWarehouse": "Branch",
             "CategoryOfWarehouse": "Branch", "PostMachineType": ""},
            {"Ref": "w2", "Description": "Нова Пошта №2", "TypeOfWarehouse": "Branch",
             "CategoryOfWarehouse": "Branch", "PostMachineType": "FullDayService"},
            {"Ref": "w3", "Description": "Нова Пошта №3", "TypeOfWarehouse": "Branch",
             "PostMachineType": "None"},
        ])
        by_ref = {w.ref: w for w in whs}
        self.assertEqual(by_ref["w1"].kind, "branch")
        self.assertEqual(by_ref["w2"].kind, "postomat")
        self.assertEqual(by_ref["w3"].kind, "branch")

    def _search_with_failing_types(self, items):
        """Types fail to load, the branch request works."""
        def answer(carrier, model, method, props=None):
            if method == "getWarehouseTypes":
                raise UserError("no method")
            return items
        self.env.registry.__dict__.pop("_np_types_failed", None)
        wh = self.env["np.warehouse"].with_context(np_carrier_id=self.carrier.id, np_city_id=self.city.id)
        with patch(CALL, side_effect=answer):
            wh.name_search("")
        return self.env["np.warehouse"].search([("city_id", "=", self.city.id)])

    def test_warehouse_class_by_name_is_the_last_try(self):
        whs = self._search_with_failing_types([
            {"Ref": "w1", "Description": "Поштомат Нова Пошта №7: вул. Тестова", "TypeOfWarehouse": "Branch"},
            {"Ref": "w2", "Description": "Відділення №2 біля Поштомат-парку", "TypeOfWarehouse": "Branch"},
        ])
        by_ref = {w.ref: w for w in whs}
        self.assertEqual(by_ref["w1"].kind, "postomat")
        self.assertEqual(by_ref["w2"].kind, "branch")

    def test_type_wins_over_fields_and_name(self):
        self.Type._np_upsert(self.carrier, TYPES)
        whs = self._search([{"Ref": "w1", "Description": "Поштомат №1", "TypeOfWarehouse": "t-branch",
                             "PostMachineType": "FullDayService"}])
        self.assertEqual(whs.kind, "branch")

    def test_changing_manual_class_recomputes_warehouses(self):
        self.Type._np_upsert(self.carrier, TYPES)
        other = self.Type.search([("ref", "=", "t-other")])
        wh = self._search([{"Ref": "w1", "Description": "Склад", "TypeOfWarehouse": "t-other"}])
        self.assertEqual(wh.kind, "branch")      # type is unknown, nothing says "parcel locker"
        other.kind_manual = "postomat"
        self.assertEqual(wh.kind, "postomat")

    def test_types_are_loaded_once_when_cache_is_empty(self):
        calls = []

        def answer(carrier, model, method, props=None):
            calls.append(method)
            return TYPES if method == "getWarehouseTypes" else [
                {"Ref": "w1", "Description": "Нова Пошта №5", "TypeOfWarehouse": "t-locker"}]
        wh = self.env["np.warehouse"].with_context(np_carrier_id=self.carrier.id, np_city_id=self.city.id)
        with patch(CALL, side_effect=answer):
            wh.name_search("")
            wh.name_search("5")
        self.assertEqual(calls.count("getWarehouseTypes"), 1)
        self.assertEqual(self.env["np.warehouse"].search([("ref", "=", "w1")]).kind, "postomat")

    def test_failed_type_load_is_not_repeated_and_does_not_break_search(self):
        calls = []

        def answer(carrier, model, method, props=None):
            calls.append(method)
            if method == "getWarehouseTypes":
                raise UserError("no method")
            return [{"Ref": "w1", "Description": "Відділення №1", "TypeOfWarehouse": "Branch"}]
        self.env.registry.__dict__.pop("_np_types_failed", None)
        wh = self.env["np.warehouse"].with_context(np_carrier_id=self.carrier.id, np_city_id=self.city.id)
        with patch(CALL, side_effect=answer):
            res1 = wh.name_search("№1")
            res2 = wh.name_search("№1")
        self.assertEqual(calls.count("getWarehouseTypes"), 1)
        self.assertEqual(len(res1), 1)
        self.assertEqual(len(res2), 1)

    def test_load_types_button(self):
        with patch(CALL, return_value=TYPES) as call:
            res = self.carrier.action_np_load_warehouse_types()
        self.assertEqual(call.call_args[0][1:3], ("Address", "getWarehouseTypes"))
        self.assertEqual(res["params"]["type"], "success")
        self.assertEqual(self.Type.search_count([("ref", "in", [t["Ref"] for t in TYPES])]), 4)
        with patch(CALL, side_effect=UserError("down")):
            self.assertEqual(self.carrier.action_np_load_warehouse_types()["params"]["type"], "warning")

    def test_warehouse_flags_and_declared_cost_are_saved(self):
        whs = self._search([
            {"Ref": "w1", "Description": "Відділення №1", "TypeOfWarehouse": "t-branch",
             "DenyToSelect": "1", "OnlyReceivingParcel": "1", "MaxDeclaredCost": "29000"},
            {"Ref": "w2", "Description": "Відділення №2", "TypeOfWarehouse": "t-branch",
             "DenyToSelect": "0", "OnlyReceivingParcel": "0", "MaxDeclaredCost": "0"},
            {"Ref": "w3", "Description": "Відділення №3", "TypeOfWarehouse": "t-branch"},
        ])
        by_ref = {w.ref: w for w in whs}
        self.assertTrue(by_ref["w1"].deny_to_select)
        self.assertTrue(by_ref["w1"].only_receiving)
        self.assertEqual(by_ref["w1"].max_declared_cost, 29000.0)
        for ref in ("w2", "w3"):
            self.assertFalse(by_ref[ref].deny_to_select)
            self.assertFalse(by_ref[ref].only_receiving)
            self.assertEqual(by_ref[ref].max_declared_cost, 0.0)

    def test_warehouse_flags_follow_the_directory_on_refresh(self):
        self._search([{"Ref": "w1", "Description": "Відділення №1", "DenyToSelect": "1"}], "№1")
        # the cached row is older than a day: the text search asks NP again
        self.env["np.warehouse"].search([("ref", "=", "w1")]).fetched_date = fields.Datetime.now() - timedelta(days=2)
        whs = self._search([{"Ref": "w1", "Description": "Відділення №1", "DenyToSelect": "0"}], "№1")
        self.assertFalse(whs.deny_to_select)

    # ---- request by class (TypeOfWarehouseRef) and cache per class ----

    def _kind_search(self, items_by_type, kind, name=""):
        calls = []

        def answer(carrier, model, method, props=None):
            calls.append(dict(props or {}, method=method))
            if (props or {}).get("Page") not in (None, "1"):
                return []   # one page per type: the next page is empty
            return items_by_type.get((props or {}).get("TypeOfWarehouseRef"), items_by_type.get(None, []))
        wh = self.env["np.warehouse"].with_context(
            np_carrier_id=self.carrier.id, np_city_id=self.city.id, np_warehouse_kind=kind)
        with patch(CALL, side_effect=answer):
            res = wh.name_search(name)
        return res, calls

    def test_request_filters_by_type_ref_of_the_class(self):
        self.Type._np_upsert(self.carrier, TYPES)
        _res, calls = self._kind_search({
            "t-locker": [{"Ref": "w1", "Description": "Нова Пошта №5", "TypeOfWarehouse": "t-locker"}]},
            "postomat")
        self.assertEqual({c["TypeOfWarehouseRef"] for c in calls}, {"t-locker"})

    def test_class_with_several_types_makes_one_request_per_type(self):
        self.Type._np_upsert(self.carrier, TYPES)
        res, calls = self._kind_search({
            "t-branch": [{"Ref": "w1", "Description": "Відділення №1", "TypeOfWarehouse": "t-branch"}],
            "t-cargo": [{"Ref": "w2", "Description": "Вантажне №2", "TypeOfWarehouse": "t-cargo"}],
        }, "branch")
        self.assertEqual(sorted({c["TypeOfWarehouseRef"] for c in calls}), ["t-branch", "t-cargo", "t-other"])
        self.assertEqual(len(res), 2)

    def test_no_known_types_means_no_filter(self):
        # emulator: the directory of types is not available, the request goes without the filter
        self.env.registry.__dict__["_np_types_failed"] = {False: fields.Datetime.now()}
        _res, calls = self._kind_search({None: [
            {"Ref": "w1", "Description": "Відділення №1", "TypeOfWarehouse": "Branch"}]}, "branch")
        self.assertEqual([c.get("Page") for c in calls], ["1"])   # the whole city: a short page is the last
        self.assertFalse(any("TypeOfWarehouseRef" in c for c in calls))

    def test_no_class_in_context_means_no_filter(self):
        self.Type._np_upsert(self.carrier, TYPES)
        _res, calls = self._kind_search({None: []}, False)
        self.assertNotIn("TypeOfWarehouseRef", calls[0])

    def test_cache_is_checked_per_class(self):
        self.Type._np_upsert(self.carrier, TYPES)
        self._kind_search({"t-branch": [
            {"Ref": "w1", "Description": "Відділення №1", "TypeOfWarehouse": "t-branch"}]}, "branch")
        # fresh branches are cached: no request for branches ...
        _res, calls = self._kind_search({}, "branch")
        self.assertFalse([c for c in calls if c["method"] == "getWarehouses"])
        # ... but parcel lockers were never loaded for this city
        _res, calls = self._kind_search({"t-locker": [
            {"Ref": "w2", "Description": "Нова Пошта №5", "TypeOfWarehouse": "t-locker"}]}, "postomat")
        self.assertEqual({c["TypeOfWarehouseRef"] for c in calls}, {"t-locker"})

    # ---- the dropdown shows one class only and no forbidden branches ----

    MIXED = [
        {"Ref": "w1", "Description": "Відділення №1", "TypeOfWarehouse": "Branch"},
        {"Ref": "w2", "Description": "Поштомат Нова Пошта №2", "TypeOfWarehouse": "Branch"},
        {"Ref": "w3", "Description": "Відділення №3", "TypeOfWarehouse": "Branch", "DenyToSelect": "1"},
        {"Ref": "w4", "Description": "Відділення №4 (видача)", "TypeOfWarehouse": "Branch",
         "OnlyReceivingParcel": "1"},
    ]

    def _names(self, kind, items=None, name="", **ctx):
        """Dropdown of the warehouses. Types of the directory are unknown (like on the emulator)."""
        self.env.registry.__dict__["_np_types_failed"] = {False: fields.Datetime.now()}
        wh = self.env["np.warehouse"].with_context(
            np_carrier_id=self.carrier.id, np_city_id=self.city.id, np_warehouse_kind=kind, **ctx)
        with patch(CALL, return_value=items or []):
            return sorted(n for _i, n in wh.name_search(name))

    def test_dropdown_of_branches_has_no_parcel_lockers(self):
        names = self._names("branch", self.MIXED, "Від")
        self.assertEqual(names, ["Відділення №1", "Відділення №4 (видача)"])

    def test_dropdown_of_parcel_lockers_has_no_branches(self):
        self.assertEqual(self._names("postomat", self.MIXED, "Від"), ["Поштомат Нова Пошта №2"])

    def test_denied_branches_are_never_shown(self):
        for kind in ("branch", "postomat", False):
            self.assertNotIn("Відділення №3", self._names(kind, self.MIXED, "Від"))

    def test_without_class_in_context_both_are_shown(self):
        names = self._names(False, self.MIXED, "Від")
        self.assertIn("Відділення №1", names)
        self.assertIn("Поштомат Нова Пошта №2", names)

    def test_sender_dropdown_has_only_branches_that_accept_parcels(self):
        names = self._names("branch", self.MIXED, "Від", np_warehouse_sending=True)
        self.assertEqual(names, ["Відділення №1"])

    def test_cached_branches_are_filtered_the_same_way(self):
        self._search(self.MIXED, "Від")      # fills the cache
        for kind, expected in (("branch", ["Відділення №1", "Відділення №4 (видача)"]),
                               ("postomat", ["Поштомат Нова Пошта №2"])):
            wh = self.env["np.warehouse"].with_context(
                np_carrier_id=self.carrier.id, np_city_id=self.city.id, np_warehouse_kind=kind)
            with patch(CALL, side_effect=UserError("down")):      # API down: only the cache
                self.assertEqual(sorted(n for _i, n in wh.name_search("№")), expected)

    def test_web_name_search_applies_the_class(self):
        self.env.registry.__dict__["_np_types_failed"] = {False: fields.Datetime.now()}
        wh = self.env["np.warehouse"].with_context(
            np_carrier_id=self.carrier.id, np_city_id=self.city.id, np_warehouse_kind="postomat")
        with patch(CALL, return_value=self.MIXED):
            res = wh.web_name_search("Від", {"display_name": {}})
        self.assertEqual([r["display_name"] for r in res], ["Поштомат Нова Пошта №2"])
