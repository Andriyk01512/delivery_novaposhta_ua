"""Delivery to an address (B1): Address.save for the recipient, its Ref in RecipientAddress.

All Nova Poshta answers are mocked (the emulator has no streets: emulator probes)."""
import json
from unittest.mock import patch

from odoo.exceptions import UserError
from odoo.tests import tagged

from .test_multi_seat import NpMultiSeatCase
from .test_ttn import CALL, NpWaybillCase, _fake_np
from .test_update import NpWindowCase, _FakeNp

LEGACY_KEYS = ("NewAddress", "RecipientCityName", "RecipientArea", "RecipientAddressName", "RecipientHouse",
               "RecipientFlat")


class _AddressOrder:
    def _address_order(self, flat="5", note="3 поверх, домофон 12"):
        order = self._confirmed_order()
        order.write({"np_delivery_kind": "address", "np_warehouse_id": False, "np_street_id": self.street.id,
                     "np_house": " 10 ", "np_flat": flat, "np_address_note": note})
        return order


@tagged("post_install", "-at_install")
class TestNpAddressWaybill(_AddressOrder, NpWaybillCase):

    def _send(self, order, fake=None):
        with patch(CALL, side_effect=fake or _fake_np()) as call:
            self._validate(order.picking_ids)
        return [(c.args[1], c.args[2], c.args[3]) for c in call.call_args_list]

    def test_address_saved_then_its_ref_in_the_waybill(self):
        order = self._address_order()
        calls = self._send(order)
        self.assertEqual([c[:2] for c in calls], [("Counterparty", "save"), ("Address", "save"),
                                                  ("InternetDocument", "save")])
        self.assertEqual(calls[1][2], {"CounterpartyRef": "rcp-1", "StreetRef": "st-sh", "BuildingNumber": "10",
                                       "Flat": "5", "Note": "3 поверх, домофон 12"})
        props = calls[2][2]
        self.assertEqual((props["RecipientAddress"], props["ServiceType"], props["Recipient"]),
                         ("addr-1", "WarehouseDoors", "rcp-1"))
        for key in LEGACY_KEYS:
            self.assertNotIn(key, props)
        picking = order.picking_ids
        self.assertEqual(picking._np_payload_dict()["RecipientAddress"], "addr-1")
        self.assertEqual(json.loads(picking.np_doc_address), {
            "street_ref": "st-sh", "street": "вул. Шевченка", "house": "10", "flat": "5",
            "note": "3 поверх, домофон 12", "recipient": "rcp-1", "ref": "addr-1"})

    def test_empty_flat_and_comment_not_sent(self):
        calls = self._send(self._address_order(flat=False, note=False))
        self.assertEqual(calls[1][2], {"CounterpartyRef": "rcp-1", "StreetRef": "st-sh", "BuildingNumber": "10"})

    def test_no_address_ref_no_waybill(self):
        base = _fake_np()

        def fake(carrier, model, method, props=None):
            if (model, method) == ("Address", "save"):
                return [{}]
            return base(carrier, model, method, props)

        order = self._address_order()
        with patch(CALL, side_effect=fake) as call, self.assertRaisesRegex(UserError, "address"):
            self._validate(order.picking_ids)
        self.assertNotIn("InternetDocument", [c.args[1] for c in call.call_args_list])
        self.env.invalidate_all()
        self.assertFalse(order.picking_ids.np_ttn_number)

    def test_cancel_clears_the_stored_address(self):
        order = self._address_order()
        self._send(order)
        picking = order.picking_ids
        with patch(CALL, return_value=[{"Ref": "doc-1"}]):
            picking.cancel_shipment()
        self.assertFalse(picking.np_doc_address or picking.np_doc_payload)

    def test_order_compared_with_the_waybill_address(self):
        order = self._address_order()
        self._send(order)
        picking = order.picking_ids
        self.assertEqual(picking._np_order_waybill_diff(), [])
        order.np_house = "10 "   # spaces only: the same address
        self.assertEqual(picking._np_order_waybill_diff(), [])
        order.np_flat = "6"
        row = {r["key"]: r for r in picking._np_order_waybill_diff()}["address"]
        self.assertTrue(row["transferable"])
        self.assertEqual((row["order"], row["waybill"]), ("вул. Шевченка, h. 10, apt. 6, 3 поверх, домофон 12",
                                                          "вул. Шевченка, h. 10, apt. 5, 3 поверх, домофон 12"))
        summary = dict(picking._np_waybill_summary())
        self.assertEqual(summary["Address"], "вул. Шевченка, h. 10, apt. 5, 3 поверх, домофон 12")
        self.assertEqual(summary["Delivery type"], "Address")


@tagged("post_install", "-at_install")
class TestNpAddressMultiSeat(_AddressOrder, NpMultiSeatCase):

    def test_two_places_to_an_address(self):
        order = self._address_order()
        order.write(order._np_seat_write_vals([
            self._seat(self.own_s, (20, 15, 10), 0.4, contents={self.coaster: 3}),
            self._seat(self.own_l, (30, 20, 10), 1.1, contents={self.vase: 1})]))
        with patch(CALL, side_effect=_fake_np()) as call:
            self._validate(order.picking_ids)
        props = call.call_args_list[-1].args[3]
        self.assertEqual((props["SeatsAmount"], len(props["OptionsSeat"]), props["RecipientAddress"],
                          props["ServiceType"]), ("2", 2, "addr-1", "WarehouseDoors"))


@tagged("post_install", "-at_install")
class TestNpAddressUpdate(NpWindowCase):
    """'Update shipping cost' window on a live waybill to an address."""

    def setUp(self):
        super().setUp()
        self.picking = self._picking(address=True)
        self.order = self.picking.sale_id
        self.old = self.picking._np_payload_dict()

    def _address_saves(self, fake):
        return [c[2] for c in fake.calls if c[:2] == ("Address", "save")]

    def test_same_address_keeps_its_ref(self):
        _w, _r, fake = self._update(np_recipient_phone="+380991112233")
        self.assertEqual(self._address_saves(fake), [])
        self.assertEqual(fake.sent["RecipientAddress"], "addr-1")

    def test_window_unchanged_sends_nothing(self):
        wiz = self._window()
        self.assertEqual(wiz.np_waybill_status, "same")

    def test_other_house_new_address_then_update(self):
        wiz = self._window(np_house="12")
        self.assertEqual(wiz.np_waybill_status, "update")
        self.assertIn("вул. Шевченка, h. 1, apt. 2 → вул. Шевченка, h. 12, apt. 2", wiz.np_waybill_status_text)
        fake = _FakeNp(self.old)
        with patch(CALL, side_effect=fake):
            wiz.button_confirm()
        self.assertEqual(self._address_saves(fake), [
            {"CounterpartyRef": "rcp-1", "StreetRef": "st-sh", "BuildingNumber": "12", "Flat": "2"}])
        self.assertEqual(fake.methods(), ["getStatusDocuments", "save", "update", "getStatusDocuments"])
        self.assertEqual(fake.sent["RecipientAddress"], "addr-new-1")
        stored = json.loads(self.picking.np_doc_address)
        self.assertEqual((stored["ref"], stored["house"]), ("addr-new-1", "12"))
        self.assertEqual(self.order.np_house, "12")
        self.assertIn("вул. Шевченка, h. 1, apt. 2 → вул. Шевченка, h. 12, apt. 2", self._note())

    def test_comment_change_is_a_new_address(self):
        _w, _r, fake = self._update(np_address_note="2 поверх")
        self.assertEqual(self._address_saves(fake)[0]["Note"], "2 поверх")
        self.assertEqual(fake.sent["RecipientAddress"], "addr-new-1")

    def test_new_recipient_gets_a_new_address(self):
        _w, _r, fake = self._update(np_recipient_first_name="Іван")
        self.assertEqual([c[:2] for c in fake.calls if c[1] == "save"],
                         [("Counterparty", "save"), ("Address", "save")])
        self.assertEqual(self._address_saves(fake)[0]["CounterpartyRef"], "rcp-new-1")
        self.assertEqual((fake.sent["Recipient"], fake.sent["RecipientAddress"]), ("rcp-new-1", "addr-new-1"))
        self.assertEqual(json.loads(self.picking.np_doc_address)["recipient"], "rcp-new-1")

    def test_address_reused_after_a_refused_update(self):
        refuse = _FakeNp(self.old, update=UserError("Nova Poshta error: no"))
        wiz, result, _f = self._update(refuse, np_house="12")
        self.assertIn("no", self._reopened(wiz, result))
        self.assertEqual(len(self._address_saves(refuse)), 1)
        self.assertFalse(self.picking.np_doc_address and json.loads(self.picking.np_doc_address)["house"] == "12")
        again = _FakeNp(self.old)
        with patch(CALL, side_effect=again):
            wiz.button_confirm()
        self.assertEqual(self._address_saves(again), [])   # the address of the first try
        self.assertEqual(again.sent["RecipientAddress"], "addr-new-1")

    def test_other_address_after_refusal_is_created_again(self):
        refuse = _FakeNp(self.old, update=UserError("Nova Poshta error: no"))
        wiz, _r, _f = self._update(refuse, np_house="12")
        wiz.np_house = "14"
        again = _FakeNp(self.old)
        with patch(CALL, side_effect=again):
            wiz.button_confirm()
        self.assertEqual([s["BuildingNumber"] for s in self._address_saves(again)], ["14"])
