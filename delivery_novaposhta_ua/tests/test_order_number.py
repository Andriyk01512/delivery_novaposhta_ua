import json
from unittest.mock import patch

from odoo.tests import tagged

from ..models import np_utils
from .test_ttn import CALL, NpWaybillCase, _fake_np
from .test_update import NpWindowCase, _FakeNp

KEY = "InfoRegClientBarcodes"


@tagged("post_install", "-at_install")
class TestOrderNumberValue(NpWaybillCase):
    """The order number in the waybill: value rules (never cut, never rewritten)."""

    def test_plain_value(self):
        self.assertEqual(np_utils.order_number_for_np(" S00023 "), ("S00023", False))
        self.assertEqual(np_utils.order_number_for_np("SO/2026/0001")[0], "SO/2026/0001")
        self.assertEqual(np_utils.order_number_for_np("A" * 36)[0], "A" * 36)

    def test_refused_values(self):
        for name in ("", "  ", False, "A" * 37, "S1,S2", "S\n1", "S\x001"):
            value, problem = np_utils.order_number_for_np(name)
            self.assertFalse(value, name)
            self.assertTrue(problem, name)

    def _props(self, **order_vals):
        order = self._confirmed_order()
        order.write(order_vals)
        with patch(CALL, side_effect=_fake_np()) as call:
            self._validate(order.picking_ids)
        return order, order.picking_ids, call.call_args_list[1].args[3]

    def test_off_by_default_no_key(self):
        self.assertFalse(self.carrier.np_send_order_number)
        _o, picking, props = self._props()
        self.assertNotIn(KEY, props)
        self.assertNotIn(KEY, json.loads(picking.np_doc_payload))

    def test_on_sends_order_name_and_stores_it(self):
        self.carrier.np_send_order_number = True
        order, picking, props = self._props()
        self.assertEqual(props[KEY], order.name)
        self.assertEqual(json.loads(picking.np_doc_payload)[KEY], order.name)

    def test_on_with_cod(self):
        self.carrier.np_send_order_number = True
        order = self._confirmed_order(cod=True)
        with patch(CALL, side_effect=_fake_np()) as call:
            self._validate(order.picking_ids)
        props = call.call_args_list[1].args[3]
        self.assertEqual(props[KEY], order.name)
        self.assertIn("BackwardDeliveryData", props)

    def test_on_postomat_and_address(self):
        self.carrier.np_send_order_number = True
        order = self._confirmed_order()
        order.write({"np_delivery_kind": "address", "np_warehouse_id": False,
                     "np_street_id": self.street.id, "np_house": "1"})
        props = self.carrier._np_document_props(order.picking_ids, order, "r", "c", address_ref="a")
        self.assertEqual(props[KEY], order.name)
        order.np_delivery_kind = "postomat"
        order.np_warehouse_id = self.branch
        props = self.carrier._np_document_props(order.picking_ids, order, "r", "c")
        self.assertEqual(props[KEY], order.name)

    def test_refused_value_not_sent_with_note(self):
        self.carrier.np_send_order_number = True
        order = self._confirmed_order()
        order.name = "S1,S2"
        with patch(CALL, side_effect=_fake_np()) as call:
            self._validate(order.picking_ids)
        self.assertNotIn(KEY, call.call_args_list[1].args[3])
        self.assertEqual(order.picking_ids.np_state, "created")   # the waybill is still created
        note = " ".join(order.picking_ids.message_ids.mapped("body"))
        self.assertIn("order number was not sent", note)
        self.assertIn("comma", note)

    def test_several_waybills_same_name(self):
        self.carrier.np_send_order_number = True
        order = self._confirmed_order()
        first = self.carrier._np_document_props(order.picking_ids, order, "r", "c")
        second = self.carrier._np_document_props(order.picking_ids.copy(), order, "r", "c")
        self.assertEqual(first[KEY], second[KEY])
        self.assertEqual(first[KEY], order.name)


@tagged("post_install", "-at_install")
class TestOrderNumberUpdate(NpWindowCase):
    """InternetDocument.update and the order number (switch on the delivery method)."""

    def setUp(self):
        self.carrier.np_send_order_number = True
        super().setUp()

    def test_snapshot_has_it_and_update_resends_it(self):
        self.assertEqual(self.old[KEY], self.order.name)
        _w, _r, fake = self._update(np_total_weight=2)
        self.assertEqual(fake.sent[KEY], self.order.name)
        self.assertEqual(json.loads(self.picking.np_doc_payload)[KEY], self.order.name)

    def test_same_values_nothing_sent(self):
        wiz = self._window()
        self.assertEqual(wiz.np_waybill_status, "same")

    def test_switch_off_drops_it_from_update(self):
        self.carrier.np_send_order_number = False
        _w, _r, fake = self._update(np_total_weight=2)
        self.assertNotIn(KEY, fake.sent)
        self.assertEqual(fake.sent["Weight"], "2.000")

    def test_switch_off_alone_is_not_a_change(self):
        self.carrier.np_send_order_number = False
        wiz = self._window()
        self.assertEqual(wiz.np_waybill_status, "same")
        fake = _FakeNp(self.old)
        with patch(CALL, side_effect=fake):
            wiz.button_confirm()
        self.assertEqual(fake.methods(), [])

    def test_old_waybill_without_it_does_not_get_it(self):
        old = {k: v for k, v in self.old.items() if k != KEY}
        self.picking.np_doc_payload = json.dumps(old)
        self.old = old
        _w, _r, fake = self._update(np_total_weight=2)
        self.assertNotIn(KEY, fake.sent)
