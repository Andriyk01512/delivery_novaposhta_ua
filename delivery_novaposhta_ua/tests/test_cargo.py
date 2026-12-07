"""Cargo type and declared value in the "Add shipping method" window (default from the carrier)."""
import math
from unittest.mock import patch

from odoo.exceptions import UserError, ValidationError
from odoo.tests import Form, tagged

from .test_payers import PRICE
from .test_ttn import CALL, NpWaybillCase, _fake_np


@tagged("post_install", "-at_install")
class TestNpCargo(NpWaybillCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._np_default_box(cls.box)

    def _form(self, order=None, carrier=None):
        return Form(self.env["choose.delivery.carrier"].with_context(
            default_order_id=(order or self._order()).id,
            default_carrier_id=(carrier or self.carrier).id))

    def _fill(self, form):
        form.np_city_id = self.city
        form.np_warehouse_id = self.branch
        form.np_recipient_last_name = "Шевченко"
        form.np_recipient_first_name = "Тарас"
        form.np_recipient_phone = "0671234567"   # the partner's phone is not used
        return form

    def _confirm(self, wiz):
        with patch(CALL, return_value=PRICE):
            wiz.button_confirm()

    def _rate_props(self, wiz):
        with patch(CALL, return_value=PRICE) as call:
            wiz._get_delivery_rate()
        return call.call_args.args[3]

    # ---- defaults ----
    def test_defaults_from_carrier(self):
        order = self._order()
        form = self._form(order)
        self.assertEqual(form.np_cargo_type, "Parcel")
        self.assertAlmostEqual(form.np_declared_value, order._np_goods_total())

    def test_declared_value_empty_when_flag_off(self):
        self.carrier.np_declared_value_from_order = False
        self.assertEqual(self._form().np_declared_value, 0.0)

    def test_other_carrier_type_is_kept_without_error(self):
        self.carrier.np_cargo_type = "Pallet"
        form = self._form()
        self.assertEqual(form.np_cargo_type, "Pallet")
        wiz = self._fill(form).save()
        self.assertEqual(self._rate_props(wiz)["CargoType"], "Pallet")
        self._confirm(wiz)
        self.assertEqual(wiz.order_id.np_cargo_type, "Pallet")

    # ---- values go to the rate, the order and the waybill ----
    def test_manual_values_in_rate_and_order(self):
        order = self._order()
        form = self._fill(self._form(order))
        form.np_cargo_type = "Documents"
        form.np_declared_value = 1234
        wiz = form.save()
        props = self._rate_props(wiz)
        self.assertEqual(props["CargoType"], "Documents")
        self.assertEqual(props["Cost"], "1234")
        # Documents: only the weight goes to the seat
        self.assertEqual(list(props["OptionsSeat"][0]), ["weight"])
        self._confirm(wiz)
        self.assertEqual(order.np_cargo_type, "Documents")
        self.assertEqual(order.np_declared_value, 1234)
        self.assertFalse(order.np_package_type_id)

    def test_declared_value_minimum_one(self):
        self.carrier.np_declared_value_from_order = False
        wiz = self._fill(self._form()).save()
        self.assertEqual(self._rate_props(wiz)["Cost"], "1")

    def test_waybill_uses_order_values(self):
        order = self._order()
        form = self._fill(self._form(order))
        form.np_cargo_type = "Documents"
        form.np_declared_value = 500
        self._confirm(form.save())
        order.np_recipient_phone = "0671234567"
        order.action_confirm()
        with patch(CALL, side_effect=_fake_np()) as np_call:
            self._validate(order.picking_ids)
        props = np_call.call_args_list[1].args[3]
        self.assertEqual(props["CargoType"], "Documents")
        self.assertEqual(props["Cost"], "500")
        self.assertEqual(list(props["OptionsSeat"][0]), ["weight"])

    def test_order_without_values_uses_carrier(self):
        self.carrier.np_cargo_type = "Pallet"
        order = self._order()
        order.write({"np_city_id": self.city.id, "np_total_weight": 2.0,
                     "np_delivery_kind": "warehouse"})
        with patch(CALL, return_value=PRICE) as call:
            self.carrier.rate_shipment(order)
        props = call.call_args.args[3]
        self.assertEqual(props["CargoType"], "Pallet")
        self.assertEqual(props["Cost"], "%d" % math.ceil(round(order._np_goods_total(), 2)))

    def test_reopen_keeps_manual_values(self):
        order = self._order()
        form = self._fill(self._form(order))
        form.np_cargo_type = "Documents"
        form.np_declared_value = 777
        self._confirm(form.save())
        with patch(CALL, return_value=PRICE):
            again = self._form(order)
        self.assertEqual(again.np_cargo_type, "Documents")
        self.assertEqual(again.np_declared_value, 777)

    def test_back_to_parcel_restores_box(self):
        form = self._form()
        form.np_cargo_type = "Documents"
        self.assertFalse(form.np_package_type_id)
        form.np_cargo_type = "Parcel"
        self.assertEqual(form.np_package_type_id, self.box)

    def test_negative_declared_value_refused(self):
        with self.assertRaises(ValidationError):
            self._order().np_declared_value = -1

    # ---- warnings (never block) ----
    def test_documents_warnings(self):
        form = self._fill(self._form())
        form.np_cargo_type = "Documents"
        form.np_cod = True
        warning = form.np_cargo_warning
        # the goods weigh 4.3 kg: no weight of documents, the hint suggests 'Parcels and cargo' (19.0.1.55.0)
        self.assertIn("The documents weigh 4.30 kg", warning)
        self.assertIn("Choose 'Parcels and cargo'", warning)
        self.assertNotIn("Choose the weight", warning)
        self.assertIn("Cash on delivery", warning)
        form.np_documents_weight = "1"
        self.assertNotIn("0.1, 0.5 or 1 kg", form.np_cargo_warning)
        # still saves and rates
        wiz = form.save()
        self.assertEqual(self._rate_props(wiz)["RedeliveryCalculate"]["CargoType"], "Money")

    def test_parcel_has_no_cargo_warning(self):
        form = self._fill(self._form())
        form.np_total_weight = 30.0
        form.np_cod = True
        self.assertFalse(form.np_cargo_warning)

    # ---- other delivery methods are untouched ----
    def test_other_carrier_untouched(self):
        other = self.env["delivery.carrier"].create({
            "name": "Fixed", "delivery_type": "fixed",
            "product_id": self.carrier.product_id.id})
        form = self._form(carrier=other)
        self.assertFalse(form.np_cargo_type)
        self.assertEqual(form.np_declared_value, 0.0)


@tagged("post_install", "-at_install")
class TestNpCargoTypes(NpWaybillCase):
    """The five types of the window, documents weights, CargoDetails, seat of cargo and pallets."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.np_box = cls.env["stock.package.type"].create({
            "name": "NP box", "packaging_length": 400, "width": 300, "height": 200, "base_weight": 0.2,
            "package_carrier_type": "novaposhta", "np_pack_ref": "pack-1"})
        cls._np_default_box(cls.np_box)
        cls.tyre = cls.env["np.tires.wheels"].create(
            {"ref": "cd-1", "name": "Шини", "weight": 9.5, "kind": "Tires"})

    _form = TestNpCargo._form
    _fill = TestNpCargo._fill
    _confirm = TestNpCargo._confirm
    _rate_props = TestNpCargo._rate_props

    def _sale_form(self, cargo, order=None):
        form = self._fill(self._form(order))
        form.np_cargo_type = cargo
        return form

    def test_window_offers_four_types_as_the_account(self):
        """'Parcels and cargo' is one item (no 'Cargo')."""
        for model in ("choose.delivery.carrier", "delivery.carrier", "sale.order"):
            values = [v for v, _l in self.env[model]._fields["np_cargo_type"].selection]
            self.assertEqual(values, ["Parcel", "Documents", "TiresWheels", "Pallet"], model)

    # ---- documents: 0.1 / 0.5 / 1 kg ----
    def test_documents_default_weight_is_snapped(self):
        form = self._sale_form("Documents")
        # goods weigh 4.3 kg: no allowed weight is chosen (before 19.0.1.55.0: 1 kg), the weight of the goods
        self.assertFalse(form.np_documents_weight)
        self.assertAlmostEqual(form.np_total_weight, 4.3, places=3)
        self.assertIn("Choose 'Parcels and cargo'", form.np_cargo_warning)
        form.np_documents_weight = "1"
        self.assertEqual(form.np_total_weight, 1.0)

    def test_documents_weight_choice_goes_to_rate(self):
        form = self._sale_form("Documents")
        form.np_documents_weight = "0.5"
        wiz = form.save()
        props = self._rate_props(wiz)
        self.assertEqual(props["Weight"], "0.500")
        self.assertEqual(props["OptionsSeat"][0], {"weight": "0.500"})
        self.assertFalse(form.np_cargo_warning and "0.1, 0.5 or 1 kg" in form.np_cargo_warning)

    def test_old_documents_order_with_other_weight_is_kept_with_hint(self):
        order = self._order()
        order.write({"carrier_id": self.carrier.id, "np_cargo_type": "Documents", "np_city_id": self.city.id,
                     "np_delivery_kind": "warehouse", "np_total_weight": 3.0,
                     "np_goods_weight": order._np_goods_weight(self.carrier)})
        form = self._form(order)
        self.assertEqual(form.np_total_weight, 3.0)
        self.assertFalse(form.np_documents_weight)
        self.assertIn("0.1, 0.5 or 1 kg", form.np_cargo_warning)

    def test_back_from_documents_restores_weight(self):
        form = self._sale_form("Documents")
        form.np_cargo_type = "Parcel"
        self.assertEqual(form.np_package_type_id, self.np_box)
        self.assertAlmostEqual(form.np_total_weight, form.np_goods_weight + 0.2, places=3)

    # ---- minimum weight and cost ----
    def test_minimum_weight_for_all_types(self):
        for cargo in ("Parcel", "Documents", "TiresWheels", "Pallet"):
            order = self._order()
            order.write({"np_city_id": self.city.id, "np_delivery_kind": "warehouse",
                         "np_cargo_type": cargo, "np_total_weight": 0.05})
            with patch(CALL, return_value=PRICE) as call:
                self.carrier.rate_shipment(order)
            props = call.call_args.args[3]
            self.assertEqual(props["Weight"], "0.100", cargo)
            self.assertEqual(props["OptionsSeat"][0]["weight"], "0.100", cargo)

    def test_cost_is_whole_and_rounded_up(self):
        form = self._sale_form("Parcel")
        form.np_declared_value = 100.01
        self.assertEqual(self._rate_props(form.save())["Cost"], "101")
        form = self._sale_form("Parcel")
        form.np_declared_value = 100.0
        self.assertEqual(self._rate_props(form.save())["Cost"], "100")

    # ---- pallets: seat without packRef ----
    def test_pallet_seat_has_typed_dimensions_without_pack_ref(self):
        form = self._sale_form("Pallet")
        form.np_length_cm, form.np_width_cm, form.np_height_cm = 120, 80, 170
        props = self._rate_props(form.save())
        seat = props["OptionsSeat"][0]
        self.assertNotIn("packRef", seat)
        self.assertEqual(
            {k: seat[k] for k in ("volumetricLength", "volumetricWidth", "volumetricHeight", "volumetricVolume")},
            {"volumetricLength": "120", "volumetricWidth": "80", "volumetricHeight": "170",
             "volumetricVolume": "1.632000"})
        self.assertEqual(props["CargoType"], "Pallet")
        self.assertNotIn("length, width and height", form.np_cargo_warning or "")

    def test_parcel_keeps_pack_ref(self):
        seat = self._rate_props(self._sale_form("Parcel").save())["OptionsSeat"][0]
        self.assertEqual(seat["packRef"], "pack-1")

    def test_pallet_without_dimensions_gets_a_hint_only(self):
        form = self._sale_form("Pallet")
        self.assertFalse(form.np_package_type_id)
        self.assertIn("length, width and height of every place", form.np_cargo_warning)
        self.assertTrue(form.save())

    # ---- tires and wheels: CargoDetails ----
    def test_tires_kind_is_shown_with_its_kind_when_the_name_does_not_say_it(self):
        """The emulator gives "R14" for a tire and for a wheel; the live API "Шина легкова R 13-14"."""
        Kinds = self.env["np.tires.wheels"]
        tire = Kinds.create({"ref": "tw02", "name": "R14", "kind": "Tires"})
        wheel = Kinds.create({"ref": "tw06", "name": "R14", "kind": "Wheels"})
        live = Kinds.create({"ref": "d7c4", "name": "Шина легкова R 13-14", "kind": "Tires"})
        self.assertEqual((tire.display_name, wheel.display_name, live.display_name),
                         ("R14: tire", "R14: wheel", "Шина легкова R 13-14"))

    # ---- tires and wheels directory ----
    def test_load_tires_wheels(self):
        items = [{"Ref": "cd-2", "Description": "Диск", "DescriptionRu": "Диск", "Weight": "8.50",
                  "DescriptionType": "Wheels"},
                 {"Ref": "cd-1", "Description": "Шина нова", "Weight": "14.90", "DescriptionType": "Tires"},
                 {"x": 1}]
        with patch(CALL, return_value=items) as call:
            result = self.carrier.action_np_load_tires_wheels()
        self.assertEqual(call.call_args.args[1:3], ("Common", "getTiresWheelsList"))
        self.assertEqual(result["params"]["type"], "success")
        self.assertEqual((self.tyre.name, self.tyre.weight, self.tyre.kind), ("Шина нова", 14.9, "Tires"))
        wheel = self.env["np.tires.wheels"].search([("ref", "=", "cd-2")])
        self.assertEqual((wheel.weight, wheel.kind), (8.5, "Wheels"))

    def test_load_retries_common_general_only_when_model_not_found(self):
        Directory = self.env["np.tires.wheels"]
        calls = []

        def fake(carrier, model, method, props=None):
            calls.append(model)
            if model == "Common":
                raise UserError("Nova Poshta error (Common.getTiresWheelsList): Method not found")
            return [{"Ref": "cd-3", "Description": "X"}]
        with patch(CALL, side_effect=fake):
            Directory._np_fetch(self.carrier, "")
        self.assertEqual(calls, ["Common", "CommonGeneral"])
        calls.clear()
        with patch(CALL, side_effect=UserError("Nova Poshta error (Common.x): API key is invalid")) as call, \
                self.assertRaises(UserError):
            Directory._np_fetch(self.carrier, "")
        self.assertEqual(call.call_count, 1)

    def test_load_tires_wheels_failure_is_a_message(self):
        with patch(CALL, side_effect=UserError("Nova Poshta error (Common.getTiresWheelsList): no method")):
            result = self.carrier.action_np_load_tires_wheels()
        self.assertEqual(result["params"]["type"], "warning")
        self.assertIn("not loaded", result["params"]["message"])
        with patch(CALL, return_value=[]):
            result = self.carrier.action_np_load_tires_wheels()
        self.assertEqual(result["params"]["type"], "warning")
        self.assertIn("no tires or wheels", result["params"]["message"])

    def test_dropdown_search_survives_api_failure(self):
        Description = self.env["np.tires.wheels"].with_context(np_carrier_id=self.carrier.id)
        with patch(CALL, side_effect=UserError("boom")):
            found = Description.name_search("Ши")
        self.assertEqual([r[0] for r in found], self.tyre.ids)
