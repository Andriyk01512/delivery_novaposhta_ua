import json
from datetime import date, timedelta
from unittest.mock import patch

import requests

from odoo import fields
from odoo.exceptions import UserError
from odoo.tests import Form, tagged

from ..models import np_utils
from ..models.np_api_client import NpApiError, NpNetworkError
from ..models.sale_order import SaleOrder
from .test_payers import PRICE
from .test_ttn import CALL, NpWaybillCase, _fake_np

NUMBER = "20450000000001"
COD = [{"PayerType": "Recipient", "CargoType": "Money", "RedeliveryString": "700"}]


def _echo_row(props, **override):
    """What getStatusDocuments shows for a waybill that holds exactly `props`."""
    cod = np_utils.backward_item(props, "Money")
    row = {
        "Number": NUMBER, "StatusCode": "1", "Status": "Created",
        "DocumentWeight": props["Weight"], "AnnouncedPrice": props["Cost"],
        "PayerType": props["PayerType"], "PaymentMethod": props["PaymentMethod"],
        "SeatsAmount": props["SeatsAmount"], "PhoneRecipient": props["RecipientsPhone"],
        # NP's flag for a return of documents alone is not known: assumed 1 with sum 0
        "Redelivery": "1" if props.get("BackwardDeliveryData") else "0",
        "RedeliverySum": cod["RedeliveryString"] if cod else "0",
    }
    row.update(override)
    return row


class _FakeNp:
    """side_effect for np.api.client.call: update, the verification request, prices, recipients.

    update: list/Exception answer of InternetDocument.update (default: success).
    status: None = echo of what was sent, callable(sent_props, old_props) -> row, or an Exception.
    """

    def __init__(self, old_payload, update=None, status=None):
        self.old = old_payload
        self.update = update
        self.status = status
        self.sent = None
        self.calls = []

    def __call__(self, carrier, model, method, props=None):
        self.calls.append((model, method, props))
        if method == "getDocumentPrice":
            return PRICE
        if (model, method) == ("Counterparty", "save"):
            n = len(self.methods("save"))
            return [{"Ref": "rcp-new-%d" % n, "ContactPerson": {"data": [{"Ref": "rcp-contact-new-%d" % n}]}}]
        if (model, method) == ("Address", "save"):
            n = len([c for c in self.calls if c[:2] == ("Address", "save")])
            return [{"Ref": "addr-new-%d" % n, "Description": "вул. Шевченка"}]
        if (model, method) == ("InternetDocument", "update"):
            self.sent = {k: v for k, v in props.items() if k != "Ref"}
            if isinstance(self.update, Exception):
                raise self.update
            if self.update is not None:
                return self.update
            return [{"Ref": "doc-1", "IntDocNumber": NUMBER, "CostOnSite": "82.5",
                     "EstimatedDeliveryDate": "22.11.2026"}]
        if (model, method) == ("TrackingDocument", "getStatusDocuments"):
            if isinstance(self.status, Exception):
                raise self.status
            if callable(self.status):
                return [self.status(self.sent or self.old, self.old)]
            return [_echo_row(self.sent or self.old)]
        raise AssertionError("unexpected call %s.%s" % (model, method))

    def methods(self, only=None):
        names = [c[1] for c in self.calls if c[1] != "getDocumentPrice"]
        return [m for m in names if m == only] if only else names


class NpWindowCase(NpWaybillCase):
    """A created waybill with editing on, changed from the 'Update shipping cost' window."""

    def setUp(self):
        super().setUp()
        self.carrier.np_allow_edit = True
        self.picking = self._picking()
        self.order = self.picking.sale_id
        self.old = json.loads(self.picking.np_doc_payload)

    def _picking(self, cod=False, address=False):
        order = self._confirmed_order(cod=cod)
        order.np_declared_value = 1000   # not below the cash on delivery amount (700)
        if address:
            order.write({"np_delivery_kind": "address", "np_warehouse_id": False,
                         "np_street_id": self.street.id, "np_house": "1", "np_flat": "2"})
        picking = order.picking_ids
        with patch(CALL, side_effect=_fake_np()):
            self._validate(picking)
        return picking

    def _form(self, order=None):
        order = order or self.order
        return Form(self.env["choose.delivery.carrier"].with_context(
            default_order_id=order.id, default_carrier_id=self.carrier.id, carrier_recompute=True))

    def _window(self, order=None, **vals):
        with patch(CALL, side_effect=_FakeNp(self.old)):
            form = self._form(order)
            for name, value in vals.items():
                setattr(form, name, value)
            return form.save()

    def _update(self, fake=None, order=None, **vals):
        """Open the window, type `vals`, press 'Update'. Returns (window, result, fake)."""
        fake = fake or _FakeNp(self.old)
        wiz = self._window(order, **vals)
        with patch(CALL, side_effect=fake):
            result = wiz.button_confirm()
        return wiz, result, fake

    def _note(self, picking=None):
        return " ".join((picking or self.picking).message_ids.mapped("body"))

    def _line(self, order=None):
        return (order or self.order).order_line.filtered("is_delivery")

    def _reopened(self, wiz, result):
        self.assertEqual((result["type"], result["res_model"], result["res_id"]),
                         ("ir.actions.act_window", "choose.delivery.carrier", wiz.id))
        return wiz.np_update_error


@tagged("post_install", "-at_install")
class TestNpUpdate(NpWindowCase):
    """'Update' of the window sends InternetDocument.update. The API is mocked."""

    # ---- availability ----
    def test_needs_the_flag(self):
        self.assertTrue(self.picking.np_can_edit)
        self.carrier.np_allow_edit = False
        self.picking.invalidate_recordset()
        self.assertFalse(self.picking.np_can_edit)
        # mode 'View only' (19.0.1.52.0): the reason is shown in gray, also when editing is off
        self.assertEqual(self.picking.np_edit_hint, "Editing waybills is off in the settings of the delivery method.")

    def test_only_for_created(self):
        self.picking.np_state = "in_transit"
        self.assertFalse(self.picking.np_can_edit)
        self.assertEqual(self.picking.np_edit_hint,
                         "Waybill status 'In transit': the parcel is already handed over, changes are not possible.")

    def test_status_code_does_not_block(self):
        """Until which status NP allows editing is unknown: only np_state == created counts."""
        self.picking.np_status_code = "2"
        self.assertTrue(self.picking.np_can_edit)

    def test_cod_and_address_waybills_are_editable(self):
        self.assertTrue(self._picking(cod=True).np_can_edit)
        picking = self._picking(address=True)
        self.assertEqual(picking._np_payload_dict()["RecipientAddress"], "addr-1")
        self.assertTrue(picking.np_can_edit)

    def test_tires_wheels_editable(self):
        """19.0.1.53.0: a waybill of 'Tires and wheels' is changed too (test_update_tires_sender.py)."""
        payload = dict(self.old, CargoDetails=[{"CargoDescription": "x", "Amount": "1"}])
        self.picking.np_doc_payload = json.dumps(payload)
        self.assertTrue(self.picking.np_can_edit)
        self.assertFalse(self.picking.np_edit_hint)

    def test_no_snapshot_blocked_with_hint(self):
        self.picking.np_doc_payload = False
        self.assertFalse(self.picking.np_can_edit)
        self.assertTrue(self.picking.np_edit_hint)

    def test_incomplete_snapshot_blocked(self):
        payload = dict(self.old)
        payload.pop("RecipientAddress")   # neither a branch nor an address
        self.picking.np_doc_payload = json.dumps(payload)
        self.assertIn("has no stored data", self.picking.np_edit_hint)

    # ---- status line ----
    def test_same_values_nothing_sent(self):
        wiz = self._window()
        self.assertEqual(wiz.np_waybill_status, "same")
        self.assertIn(NUMBER, wiz.np_waybill_status_text)
        fake = _FakeNp(self.old)
        with patch(CALL, side_effect=fake):
            wiz.button_confirm()
        self.assertEqual(fake.methods(), [])
        self.assertTrue(self._line())   # the window works as before: delivery line set

    def test_status_lists_changes(self):
        wiz = self._window(np_total_weight=5, np_payer_type="Sender")
        self.assertEqual(wiz.np_waybill_status, "update")
        text = wiz.np_waybill_status_text
        self.assertIn("will be updated in Nova Poshta", text)
        self.assertIn("Weight, kg: 4.600 → 5.000", text)
        self.assertIn("Delivery payer: Recipient → Sender", text)

    def test_status_locked_with_reason(self):
        self.picking.np_state = "in_transit"
        wiz = self._window()
        self.assertEqual(wiz.np_waybill_status, "locked")
        self.assertTrue(wiz.np_view_only)
        self.assertIn("Waybill status 'In transit'", wiz.np_waybill_status_text)
        self.carrier.np_allow_edit = False
        self.picking.np_state = "created"
        wiz = self._window()
        self.assertEqual(wiz.np_waybill_status, "locked")
        self.assertIn("Editing waybills is off", wiz.np_waybill_status_text)

    def test_locked_waybill_view_only(self):
        """Mode 'View only' (19.0.1.52.0): fields read only, 'Update' / 'Get rate' change nothing,
        the order is not written either (decision of the owner)."""
        self.carrier.np_allow_edit = False
        payer = self.order.np_payer_type
        with patch(CALL, side_effect=_FakeNp(self.old)):
            form = self._form()
            with self.assertRaises(AssertionError):   # read only in the form
                form.np_payer_type = "Sender"
            wiz = form.save()
        fake = _FakeNp(self.old)
        with patch(CALL, side_effect=fake):
            with self.assertRaisesRegex(UserError, "Editing waybills is off"):
                wiz.button_confirm()
            with self.assertRaisesRegex(UserError, "Editing waybills is off"):
                wiz.update_price()
        self.assertEqual(fake.methods(), [])
        self.assertEqual(self.order.np_payer_type, payer)

    def test_no_waybill_no_status(self):
        order = self._order()
        order.carrier_id = self.carrier
        with patch(CALL, side_effect=_FakeNp(self.old)):
            self.assertFalse(self._form(order).np_waybill_status)

    def test_waybill_fields_from_snapshot(self):
        wiz = self._window()
        self.assertEqual(wiz.np_doc_description, self.old["Description"])
        self.assertEqual(wiz.np_doc_payment_method, self.old["PaymentMethod"])
        self.assertEqual(wiz.np_doc_send_date.strftime("%d.%m.%Y"), self.old["DateTime"])

    def test_numbers_in_the_locale_of_the_user(self):
        self.env["res.lang"]._lang_get("en_US").write({"decimal_point": ",", "thousands_sep": " "})
        text = self._window(np_total_weight=0.3, np_declared_value=1500).np_waybill_status_text
        self.assertIn("Weight, kg: 4,600 → 0,300", text)
        self.assertIn("→ 1 500", text)

    # ---- request ----
    def test_request_is_stored_data_plus_window_plus_ref(self):
        _w, _r, fake = self._update(np_total_weight=2, np_declared_value=1500, np_doc_description="Gift",
                                    np_recipient_phone="0991112233")
        call = [c for c in fake.calls if c[1] == "update"][0]
        self.assertEqual(call[0], "InternetDocument")
        self.assertEqual(call[2]["Ref"], "doc-1")
        expected = dict(self.old, Weight="2.000", Cost="1500", Description="Gift", RecipientsPhone="380991112233")
        expected["OptionsSeat"] = [dict(self.old["OptionsSeat"][0], weight="2.000")]
        self.assertEqual(fake.sent, expected)
        self.assertNotIn("save", fake.methods())   # same recipient, nothing re-created
        self.assertNotIn("apiKey", json.dumps(call[2]))

    def test_get_rate_sends_nothing_and_keeps_order(self):
        before = (self.order.np_payer_type, self.order.np_total_weight)
        wiz = self._window(np_payer_type="Sender", np_total_weight=7)
        fake = _FakeNp(self.old)
        with patch(CALL, side_effect=fake):
            wiz.update_price()                 # 'Get rate'
            wiz._onchange_np_rate_inputs()     # recalculation while typing
        self.assertEqual(fake.methods(), [])
        self.assertTrue([c for c in fake.calls if c[1] == "getDocumentPrice"])
        self.assertEqual((self.order.np_payer_type, self.order.np_total_weight), before)
        self.assertEqual(json.loads(self.picking.np_doc_payload), self.old)

    def test_payment_form_and_date(self):
        day = fields.Date.context_today(self.env.user) + timedelta(days=3)
        _w, _r, fake = self._update(np_doc_payment_method="NonCash", np_doc_send_date=day)
        self.assertEqual((fake.sent["PaymentMethod"], fake.sent["DateTime"]),
                         ("NonCash", day.strftime("%d.%m.%Y")))

    def test_send_date_limits(self):
        today = fields.Date.context_today(self.env.user)
        last = today + timedelta(days=6)
        self.assertEqual(self._window(np_doc_send_date=last).np_waybill_status, "update")
        late = self._window(np_doc_send_date=last + timedelta(days=1))
        self.assertEqual(late.np_waybill_status, "invalid")
        self.assertIn("cannot be later", late.np_waybill_status_text)
        early = self._window(np_doc_send_date=today - timedelta(days=1))
        self.assertEqual(early.np_waybill_status, "invalid")
        self.assertIn("cannot be earlier", early.np_waybill_status_text)
        # every button checks it, nothing goes to Nova Poshta
        for button in ("button_confirm", "update_price"):
            with patch(CALL) as call, self.assertRaises(UserError):
                getattr(late, button)()
            call.assert_not_called()

    def test_old_send_date_of_waybill_does_not_block_other_changes(self):
        old = dict(self.old, DateTime=(fields.Date.context_today(self.env.user) - timedelta(days=2)
                                       ).strftime("%d.%m.%Y"))
        self.picking.np_doc_payload = json.dumps(old)
        self.old = old
        wiz = self._window(np_total_weight=2)
        self.assertEqual(wiz.np_waybill_status, "update")

    def test_empty_description_refused(self):
        # emptied in the form: built again from the goods (test_description.py), never sent empty
        wiz = self._window(np_doc_description="  ")
        self.assertTrue(wiz.np_doc_description.strip())
        # empty without the form (no onchange): the update refuses it before any request
        wiz.np_doc_description = "  "
        self.assertEqual(wiz.np_waybill_status, "invalid")
        with patch(CALL) as call, self.assertRaises(UserError):
            wiz.button_confirm()
        call.assert_not_called()

    def test_city_and_branch(self):
        city = self.env["np.city"].create({"ref": "city-2", "name": "Одеса"})
        branch = self.env["np.warehouse"].create({"ref": "wh-2", "name": "Відділення №7", "city_id": city.id})
        _w, _r, fake = self._update(np_city_id=city, np_warehouse_id=branch)
        self.assertEqual((fake.sent["CityRecipient"], fake.sent["RecipientAddress"]), ("city-2", "wh-2"))
        self.assertEqual((self.order.np_city_id, self.order.np_warehouse_id), (city, branch))
        self.assertIn("City: Львів → Одеса", self._note())

    def test_branch_to_address(self):
        """Branch -> address: Address.save for the recipient of the waybill, then the update with its Ref.
        NOT CONFIRMED on the real API (emulator probes)."""
        _w, _r, fake = self._update(np_delivery_kind="address", np_street_id=self.street, np_house="1")
        self.assertEqual(fake.methods(), ["getStatusDocuments", "save", "update", "getStatusDocuments"])
        saved = [c[2] for c in fake.calls if c[:2] == ("Address", "save")][0]
        self.assertEqual(saved, {"CounterpartyRef": "rcp-1", "StreetRef": "st-sh", "BuildingNumber": "1"})
        sent = fake.sent
        self.assertEqual((sent["RecipientAddress"], sent["ServiceType"]), ("addr-new-1", "WarehouseDoors"))
        for key in ("NewAddress", "RecipientAddressName", "RecipientHouse"):
            self.assertNotIn(key, sent)
        self.assertEqual(self.order.np_delivery_kind, "address")
        stored = json.loads(self.picking.np_doc_address)
        self.assertEqual((stored["ref"], stored["recipient"], stored["street_ref"], stored["house"]),
                         ("addr-new-1", "rcp-1", "st-sh", "1"))
        self.assertIn("Branch / address: Відділення №1 → вул. Шевченка, h. 1", self._note())

    def test_address_to_branch(self):
        picking = self._picking(address=True)
        old = picking._np_payload_dict()
        self.assertEqual((old["RecipientAddress"], old["ServiceType"]), ("addr-1", "WarehouseDoors"))
        _w, _r, fake = self._update(_FakeNp(old), order=picking.sale_id,
                                    np_delivery_kind="warehouse", np_warehouse_id=self.branch)
        sent = fake.sent
        self.assertEqual((sent["RecipientAddress"], sent["ServiceType"]), ("wh-1", "WarehouseWarehouse"))
        self.assertNotIn(("Address", "save"), [c[:2] for c in fake.calls])
        self.assertFalse(picking.np_doc_address)

    def test_cargo_type_and_box(self):
        _w, _r, fake = self._update(np_package_type_id=self.box)
        self.assertEqual(fake.sent["CargoType"], "Parcel")
        seat = fake.sent["OptionsSeat"][0]
        self.assertEqual((seat["volumetricLength"], seat["volumetricWidth"], seat["volumetricHeight"]),
                         ("30", "20", "10"))
        self.assertEqual(fake.sent["SeatsAmount"], "1")

    def test_tires_wheels_refused(self):
        wiz = self._window()
        wiz.np_cargo_type = "TiresWheels"
        self.assertEqual(wiz.np_waybill_status, "invalid")
        with patch(CALL) as call, self.assertRaises(UserError):
            wiz.button_confirm()
        call.assert_not_called()

    def test_third_person_refused(self):
        wiz = self._window(np_payer_type="ThirdPerson")
        self.assertEqual(wiz.np_waybill_status, "invalid")
        with patch(CALL) as call, self.assertRaises(UserError):
            wiz.button_confirm()
        call.assert_not_called()

    def test_stored_third_person_forces_non_cash(self):
        old = dict(self.old, PayerType="ThirdPerson", PaymentMethod="NonCash")
        self.picking.np_doc_payload = json.dumps(old)
        self.order.np_payer_type = "ThirdPerson"
        _w, _r, fake = self._update(_FakeNp(old), np_doc_description="New text", np_doc_payment_method="Cash")
        self.assertEqual((fake.sent["PayerType"], fake.sent["PaymentMethod"]), ("ThirdPerson", "NonCash"))

    # ---- cash on delivery (NOT CONFIRMED on the real API: the update page does not list it) ----
    def test_cod_always_sent_in_full(self):
        picking = self._picking(cod=True)
        old = picking._np_payload_dict()
        self.assertEqual(old["BackwardDeliveryData"], COD)
        _w, _r, fake = self._update(_FakeNp(old), order=picking.sale_id, np_total_weight=2)
        self.assertEqual(fake.sent["BackwardDeliveryData"], COD)

    def test_cod_switched_on(self):
        _w, _r, fake = self._update(np_cod=True, np_cod_amount=700)
        self.assertEqual(fake.sent["BackwardDeliveryData"], COD)
        self.assertTrue(self.order.np_cod)
        self.assertEqual(self.picking.np_cod_state, "pending")

    def test_cod_switched_off(self):
        picking = self._picking(cod=True)
        _w, result, fake = self._update(_FakeNp(picking._np_payload_dict()), order=picking.sale_id, np_cod=False)
        self.assertNotIn("BackwardDeliveryData", fake.sent)
        self.assertFalse(picking.sale_id.np_cod)
        self.assertEqual((picking.np_cod_state, picking.np_cod_fee), ("none", 0.0))
        self.assertEqual(result["params"]["type"], "success")   # NP shows Redelivery 0: confirmed

    def test_declared_value_below_cod_refused(self):
        picking = self._picking(cod=True)
        wiz = self._window(picking.sale_id, np_declared_value=500)
        self.assertEqual(wiz.np_waybill_status, "invalid")
        self.assertIn("less than the cash on delivery amount", wiz.np_waybill_status_text)
        with patch(CALL) as call, self.assertRaises(UserError):
            wiz.button_confirm()
        call.assert_not_called()

    def test_cod_mismatch_is_red(self):
        picking = self._picking(cod=True)
        wrong = lambda sent, old: _echo_row(sent, Redelivery="0", RedeliverySum="0")
        _w, result, _f = self._update(_FakeNp(picking._np_payload_dict(), status=wrong),
                                      order=picking.sale_id, np_total_weight=2)
        self.assertEqual(result["params"]["type"], "danger")
        self.assertTrue(result["params"]["sticky"])
        self.assertIn("Cash on delivery in the waybill does not match", result["params"]["message"])
        self.assertIn("text-danger", self._note(picking))

    def test_cod_not_returned_is_red(self):
        """The emulator returns no Redelivery: with cash on delivery that is a problem, not silence."""
        picking = self._picking(cod=True)
        bare = lambda sent, old: {"Number": NUMBER, "StatusCode": "1"}
        _w, result, _f = self._update(_FakeNp(picking._np_payload_dict(), status=bare),
                                      order=picking.sale_id, np_total_weight=2)
        self.assertEqual(result["params"]["type"], "danger")
        self.assertIn("nothing", result["params"]["message"])

    def test_cod_confirmed_no_warning(self):
        picking = self._picking(cod=True)
        _w, result, _f = self._update(_FakeNp(picking._np_payload_dict()), order=picking.sale_id, np_total_weight=2)
        self.assertEqual(result["params"]["type"], "success")

    def test_cod_row_matches(self):
        props = dict(self.old, BackwardDeliveryData=COD)
        self.assertTrue(np_utils.cod_row_matches({"Redelivery": "1", "RedeliverySum": "700.00"}, props))
        self.assertFalse(np_utils.cod_row_matches({"Redelivery": "1", "RedeliverySum": "600"}, props))
        self.assertFalse(np_utils.cod_row_matches({"Redelivery": "1"}, props))
        self.assertFalse(np_utils.cod_row_matches({}, props))
        self.assertFalse(np_utils.cod_row_matches(None, props))
        self.assertTrue(np_utils.cod_row_matches({"Redelivery": "0", "RedeliverySum": "0"}, self.old))
        self.assertFalse(np_utils.cod_row_matches({"Redelivery": "1", "RedeliverySum": "700"}, self.old))

    # ---- recipient ----
    def test_new_name_creates_recipient(self):
        _w, _r, fake = self._update(np_recipient_first_name="Іван")
        saves = [c[2] for c in fake.calls if c[1] == "save"]
        self.assertEqual(len(saves), 1)
        self.assertEqual((saves[0]["FirstName"], saves[0]["Phone"]), ("Іван", "380671234567"))
        self.assertEqual((fake.sent["Recipient"], fake.sent["ContactRecipient"]), ("rcp-new-1", "rcp-contact-new-1"))
        self.assertEqual(self.order.np_recipient_first_name, "Іван")
        self.assertIn("Recipient: Шевченко Тарас → Шевченко Іван", self._note())

    def test_recipient_reused_after_failure(self):
        refuse = _FakeNp(self.old, update=UserError("Nova Poshta error: no"))
        wiz, result, _f = self._update(refuse, np_recipient_first_name="Іван")
        self.assertIn("no", self._reopened(wiz, result))
        self.assertEqual(len(refuse.methods("save")), 1)
        again = _FakeNp(self.old)
        with patch(CALL, side_effect=again):
            wiz.button_confirm()
        self.assertEqual(again.methods("save"), [])   # the recipient of the first try
        self.assertEqual(again.sent["Recipient"], "rcp-new-1")
        self.assertFalse(wiz.np_update_error)

    def test_other_phone_creates_another_recipient(self):
        refuse = _FakeNp(self.old, update=UserError("Nova Poshta error: no"))
        wiz, _r, _f = self._update(refuse, np_recipient_first_name="Іван")
        wiz.np_recipient_phone = "+380991112233"
        again = _FakeNp(self.old)
        with patch(CALL, side_effect=again):
            wiz.button_confirm()
        self.assertEqual(len(again.methods("save")), 1)

    # ---- success ----
    def test_success_updates_odoo_order_and_line(self):
        _w, result, fake = self._update(np_total_weight=2, np_payer_type="Sender")
        self.assertEqual(fake.methods(), ["getStatusDocuments", "update", "getStatusDocuments"])
        self.assertEqual(result["params"]["type"], "success")
        self.assertIn("delivery line are updated", result["params"]["message"])
        picking = self.picking
        self.assertEqual(json.loads(picking.np_doc_payload), dict(
            self.old, Weight="2.000", PayerType="Sender",
            OptionsSeat=[dict(self.old["OptionsSeat"][0], weight="2.000")]))
        self.assertEqual((picking.np_cost_on_site, picking.np_estimated_date), (82.5, date(2026, 11, 22)))
        self.assertEqual((self.order.np_total_weight, self.order.np_payer_type), (2.0, "Sender"))
        self.assertTrue(self._line())
        self.assertFalse(self.order.np_waybill_diff)
        note = self._note()
        self.assertIn("4.600 → 2.000", note)
        self.assertIn("75.20 → 82.50", note)
        self.assertNotIn("shows other data", note)

    def test_new_phone_used_for_tracking(self):
        self._update(np_recipient_phone="0991112233")
        self.assertEqual(self.picking._np_tracking_phone(), "380991112233")

    def test_order_error_keeps_waybill_change(self):
        def invoiced(records, carrier, amount):
            raise UserError("You can not update the shipping costs on an order where it was already invoiced!")
        with patch.object(SaleOrder, "set_delivery_line", invoiced, create=True):
            _w, result, _f = self._update(np_payer_type="Sender")
        self.assertEqual(json.loads(self.picking.np_doc_payload)["PayerType"], "Sender")
        self.assertEqual(result["params"]["type"], "warning")
        self.assertIn("already invoiced", result["params"]["message"])
        self.assertIn("already invoiced", self._note())

    # ---- refusal ----
    def test_refusal_changes_nothing(self):
        refuse = UserError("Nova Poshta error (InternetDocument.update): Weight is invalid")
        before = (self.picking.np_doc_payload, self.picking.np_cost_on_site)
        wiz, result, fake = self._update(_FakeNp(self.old, update=refuse), np_total_weight=2)
        error = self._reopened(wiz, result)
        self.assertIn("Weight is invalid", error)
        self.assertIn("unchanged", error)
        self.assertEqual(fake.methods(), ["getStatusDocuments", "update"])   # status first
        self.assertEqual((self.picking.np_doc_payload, self.picking.np_cost_on_site), before)
        self.assertEqual(self.order.np_total_weight, 4.6)
        self.assertFalse(self._line())

    def _print_label(self):
        prefix = "%s-%s-" % (self.carrier._get_delivery_label_prefix(), NUMBER)
        self.env["ir.attachment"].create({
            "name": prefix + "pdf_100x100.pdf", "raw": b"%PDF", "res_model": "stock.picking",
            "res_id": self.picking.id})

    def test_label_printed_in_odoo_blocks_update(self):
        self._print_label()
        wiz = self._window()
        self.assertEqual(wiz.np_waybill_status, "locked")
        self.assertEqual(wiz.np_waybill_status_text,
                         "The label is printed. Nova Poshta does not allow changing the waybill after printing.")
        with patch(CALL, side_effect=_FakeNp(self.old)) as call:
            with self.assertRaises(UserError):
                wiz.button_confirm()
        self.assertNotIn("update", [c.args[2] for c in call.call_args_list])
        self.assertEqual(json.loads(self.picking.np_doc_payload), self.old)
        self.assertEqual(self.order.np_total_weight, 4.6)   # the order is not written either

    def test_printed_in_np_account_gives_clear_message(self):
        fake = _FakeNp(self.old, update=NpApiError(
            "Nova Poshta error (InternetDocument.update): Document is already printed", ["20000200154"],
            np_text="Document is already printed"))
        wiz, result, _f = self._update(fake, np_total_weight=2)
        error = self._reopened(wiz, result)
        self.assertIn("The label is printed. Nova Poshta does not allow changing the waybill after printing.", error)
        self.assertIn("Nova Poshta answer: Document is already printed (codes 20000200154)", error)
        self.assertTrue(self.picking.np_edit_blocked)
        self.assertIn("20000200154", self._note())          # the answer stays on the transfer
        self.assertEqual(json.loads(self.picking.np_doc_payload), self.old)
        self.assertEqual(self.order.np_total_weight, 4.6)

    def test_printed_known_by_text_without_code(self):
        fake = _FakeNp(self.old, update=UserError(
            "Nova Poshta error (InternetDocument.update): Document is already printed"))
        wiz, result, _f = self._update(fake, np_total_weight=2)
        self.assertIn("The label is printed.", self._reopened(wiz, result))
        self.assertTrue(self.picking.np_edit_blocked)

    # ---- verification ----
    def test_mismatch_warns_in_chatter_and_keeps_local_data(self):
        # DocumentWeight is the billable weight: more than sent is fine, less is a mismatch
        wrong = lambda sent, old: _echo_row(sent, DocumentWeight="1.000", AnnouncedPrice="777")
        with self.assertLogs("odoo.addons.delivery_novaposhta_ua.models.delivery_carrier", "WARNING") as logs:
            _w, result, _f = self._update(_FakeNp(self.old, status=wrong), np_total_weight=2, np_declared_value=1500)
        self.assertEqual(result["params"]["type"], "warning")
        note = self._note()
        self.assertIn("DocumentWeight", note)
        self.assertIn("AnnouncedPrice", note)
        self.assertTrue(any("DocumentWeight" in line for line in logs.output))
        # not rolled back silently: Odoo holds what was sent and says so
        self.assertEqual(json.loads(self.picking.np_doc_payload)["Weight"], "2.000")

    def test_verification_request_failure_is_a_warning_not_an_error(self):
        _w, result, _f = self._update(_FakeNp(self.old, status=UserError("Nova Poshta: down")), np_total_weight=2)
        self.assertEqual(result["params"]["type"], "warning")
        self.assertIn("verify", self._note())
        self.assertEqual(json.loads(self.picking.np_doc_payload)["Weight"], "2.000")

    def _verify(self, status):
        _w, result, _f = self._update(_FakeNp(self.old, status=status), np_total_weight=2, np_declared_value=1500)
        return result, self._note()

    def test_answer_without_fields_is_neutral(self):
        result, note = self._verify(lambda sent, old: {"Number": NUMBER, "StatusCode": "1"})
        self.assertEqual(result["params"]["type"], "success")
        self.assertIn("returned no data to compare", note)
        self.assertNotIn("shows other data", note)

    def test_answer_with_empty_values_is_neutral(self):
        result, note = self._verify(lambda sent, old: {
            "Number": NUMBER, "StatusCode": "1", "DocumentWeight": "", "AnnouncedPrice": None,
            "PhoneRecipient": "", "PayerType": "  "})
        self.assertEqual(result["params"]["type"], "success")
        self.assertIn("returned no data to compare", note)

    def test_matching_answer_has_no_warning_and_no_neutral_line(self):
        result, note = self._verify(lambda sent, old: _echo_row(sent))
        self.assertEqual(result["params"]["type"], "success")
        self.assertNotIn("returned no data to compare", note)
        self.assertNotIn("shows other data", note)

    def test_partial_answer_only_compares_what_is_there(self):
        result, note = self._verify(lambda sent, old: {"Number": NUMBER, "DocumentWeight": "2", "PhoneRecipient": ""})
        self.assertNotIn("shows other data", note)
        self.assertNotIn("returned no data to compare", note)

    def test_diff_skips_what_np_does_not_return(self):
        self.assertEqual(np_utils.waybill_row_diff({"Number": NUMBER, "DocumentWeight": ""}, self.old), {})

    # ---- timeout ----
    def test_timeout_but_applied_is_success(self):
        fake = _FakeNp(self.old, update=NpNetworkError("Nova Poshta did not answer in time."))
        _w, result, _f = self._update(fake, np_total_weight=2)
        self.assertEqual(fake.methods(),
                         ["getStatusDocuments", "update", "getStatusDocuments", "getStatusDocuments"])
        self.assertIn("did not answer in time", result["params"]["message"])
        self.assertEqual(json.loads(self.picking.np_doc_payload)["Weight"], "2.000")
        self.assertEqual(self.order.np_total_weight, 2.0)   # a clear success: the order follows
        self.assertTrue(self._line())
        self.assertIn("check request", self._note())

    def test_timeout_and_not_applied(self):
        # heavier: NP still showing the old (smaller) billable weight means the change is not applied
        fake = _FakeNp(self.old, update=NpNetworkError("timeout"), status=lambda sent, old: _echo_row(old))
        wiz, result, _f = self._update(fake, np_total_weight=6)
        self.assertIn("NOT changed", self._reopened(wiz, result))
        self.assertEqual(json.loads(self.picking.np_doc_payload), self.old)
        self.assertEqual(self.order.np_total_weight, 4.6)

    def test_timeout_and_check_fails_warns(self):
        fake = _FakeNp(self.old, update=NpNetworkError("timeout"), status=UserError("down"))
        wiz, result, _f = self._update(fake, np_total_weight=2)
        self.assertIn("may differ", self._reopened(wiz, result))
        self.assertIn("may differ", self._note())   # the transfer keeps the warning, not silence
        self.assertEqual(json.loads(self.picking.np_doc_payload), self.old)
        self.assertEqual(self.order.np_total_weight, 4.6)
        self.assertFalse(self._line())

    def test_timeout_change_cannot_be_checked(self):
        """A new description is not returned by getStatusDocuments: the check cannot tell."""
        fake = _FakeNp(self.old, update=NpNetworkError("timeout"))
        wiz, result, _f = self._update(fake, np_doc_description="New text")
        self.assertIn("could not tell", self._reopened(wiz, result))
        self.assertEqual(json.loads(self.picking.np_doc_payload), self.old)

    def test_empty_answer_is_checked_too(self):
        _w, result, fake = self._update(_FakeNp(self.old, update=[]), np_total_weight=2)
        self.assertIn("getStatusDocuments", fake.methods())
        self.assertEqual(json.loads(self.picking.np_doc_payload)["Weight"], "2.000")
        self.assertTrue(result["params"]["message"])

    def test_http_timeout_is_a_network_error(self):
        from ..models.np_api_client import post_np
        with patch("requests.post", side_effect=requests.Timeout()), self.assertRaises(NpNetworkError):
            post_np("http://x", "k", "InternetDocument", "update", {})
        with patch("requests.post", side_effect=requests.ConnectionError()), self.assertRaises(NpNetworkError):
            post_np("http://x", "k", "InternetDocument", "update", {})

    # ---- guards ----
    def test_cancel_clears_editing(self):
        def fake(carrier, model, method, props=None):
            if method == "getStatusDocuments":
                return [{"Number": NUMBER, "StatusCode": "1", "Status": "Created"}]
            return [{"Ref": "doc-1"}]
        with patch(CALL, side_effect=fake):
            self.picking.cancel_shipment()
        self.assertFalse(self.picking.np_can_edit)
