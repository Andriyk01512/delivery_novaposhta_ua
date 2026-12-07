from unittest.mock import patch

from odoo import fields
from odoo.exceptions import UserError
from odoo.tests import tagged

from .test_status import NpStatusCase
from .test_ttn import CALL, _fake_np

ACTIVITY = "delivery_novaposhta_ua.mail_activity_type_np_attention"


class NpReturnCase(NpStatusCase):
    """A done NP transfer and helpers for the standard return wizard."""

    def _wizard_return(self, picking):
        """Create a return transfer through the standard wizard (nothing is validated)."""
        wizard = self.env["stock.return.picking"].with_context(
            active_id=picking.id, active_ids=picking.ids, active_model="stock.picking").create({})
        wizard.action_create_returns_all()
        return picking.return_ids

    def _np_picking(self, cod=False):
        picking = self._confirmed_order(cod=cod).picking_ids
        with patch(CALL, side_effect=_fake_np()):
            self._validate(picking)
        return picking

    def _activities(self, picking):
        atype = self.env.ref(ACTIVITY)
        return picking.activity_ids.filtered(lambda a: a.activity_type_id == atype)


@tagged("post_install", "-at_install")
class TestNpGoodsReturned(NpReturnCase):
    """Button 'Goods returned' and the moment the state becomes 'returned'."""

    def test_button_opens_standard_wizard_in_refused_and_returning(self):
        for code in ("103", "105"):
            self.picking._np_apply_status(code, "x")
            action = self.picking.action_np_goods_returned()
            self.assertEqual(action["res_model"], "stock.return.picking")
            self.assertEqual(action["context"]["active_id"], self.picking.id)
            self.assertEqual(action["context"]["active_model"], "stock.picking")

    def test_button_not_for_other_states(self):
        for code in ("7", "9", "106", "124", "3", "101"):
            with self.subTest(code=code):
                self.picking._np_apply_status(code, "x")
                with self.assertRaises(UserError):
                    self.picking.action_np_goods_returned()

    def test_button_visibility_rule_in_the_view(self):
        arch = self.env["stock.picking"].get_view(
            self.env.ref("stock_delivery.view_picking_withcarrier_out_form").id)["arch"]
        self.assertIn("action_np_goods_returned", arch)

    def test_opening_the_wizard_changes_nothing(self):
        self.picking._np_apply_status("103", "x")
        self.picking.action_np_goods_returned()
        self.assertEqual(self.picking.np_state, "refused")
        self.assertFalse(self.picking.return_ids)

    def test_creating_the_return_does_not_change_the_state(self):
        self.picking._np_apply_status("103", "x")
        ret = self._wizard_return(self.picking)
        self.assertTrue(ret)
        self.assertNotEqual(ret.state, "done")
        self.assertEqual(self.picking.np_state, "refused")
        self.assertFalse(self.picking.np_status_final)

    def test_cancelling_the_return_does_not_change_the_state(self):
        self.picking._np_apply_status("105", "x")
        ret = self._wizard_return(self.picking)
        ret.action_cancel()
        self.assertEqual(ret.state, "cancel")
        self.assertEqual(self.picking.np_state, "returning")

    def test_done_return_sets_returned(self):
        for code, name in (("103", "refused"), ("105", "returning")):
            with self.subTest(code=code):
                picking = self._np_picking(cod=True)
                picking._np_apply_status(code, "x")
                self.assertEqual(picking.np_state, name)
                ret = self._wizard_return(picking)
                self._validate(ret)
                self.assertEqual(ret.state, "done")
                self.assertEqual(picking.np_state, "returned")
                self.assertTrue(picking.np_status_final)
                self.assertEqual(picking.np_cod_state, "not_received")
                self.assertIn(ret.name, picking.message_ids[0].body)

    def test_any_done_return_counts(self):
        """A return made with the standard Return button of the form is the same thing."""
        self.picking._np_apply_status("103", "x")
        ret = self._wizard_return(self.picking)   # same wizard the standard button opens
        self._validate(ret)
        self.assertEqual(self.picking.np_state, "returned")

    def test_return_in_other_states_changes_nothing(self):
        for code, state in (("9", "received"), ("106", "received"), ("7", "at_branch"), ("124", "destroyed")):
            with self.subTest(code=code):
                picking = self._np_picking()
                picking._np_apply_status(code, "x")
                self._validate(self._wizard_return(picking))
                self.assertEqual(picking.np_state, state)

    def test_return_of_another_carrier_is_not_touched(self):
        picking = self._confirmed_order(carrier=self.fixed_carrier).picking_ids
        self._validate(picking)
        self._validate(self._wizard_return(picking))
        self.assertFalse(picking.np_state)

    def test_polling_does_not_undo_returned(self):
        self.picking._np_apply_status("103", "x")
        self._validate(self._wizard_return(self.picking))
        self.assertEqual(self.picking.np_state, "returned")
        self.picking._np_apply_status("105", "Storage ended")
        self.assertEqual(self.picking.np_state, "returned")
        self.assertTrue(self.picking.np_status_final)
        self.assertEqual(self.picking.np_status_code, "105")   # the code is still stored
        self.assertNotIn(self.picking, self.env["stock.picking"].search(self.picking._np_tracking_domain()))

    def test_returned_is_not_polled_even_with_a_linked_waybill(self):
        self.picking.np_linked_number = "20450000000888"
        self.picking._np_apply_status("103", "x")
        self.assertIn(self.picking, self.env["stock.picking"].search(self.picking._np_tracking_domain()))
        self._validate(self._wizard_return(self.picking))
        self.assertNotIn(self.picking, self.env["stock.picking"].search(self.picking._np_tracking_domain()))

    def test_nothing_is_returned_to_stock_by_us(self):
        """Our code never validates a return: without validation the stock does not change."""
        self.picking._np_apply_status("103", "x")
        ret = self._wizard_return(self.picking)
        self.assertNotEqual(ret.state, "done")


@tagged("post_install", "-at_install")
class TestNpAttentionActivity(NpReturnCase):
    """One open activity per parcel, whatever the reason; closed when the goods are returned."""

    def test_one_activity_when_refused(self):
        self.picking._np_apply_status("103", "Refused")
        self.assertEqual(len(self._activities(self.picking)), 1)
        self.picking._np_apply_status("103", "Refused")   # same code again (a poll)
        self.picking._np_apply_status("102", "Refused 2")   # same state, other code
        self.assertEqual(len(self._activities(self.picking)), 1)

    def test_state_change_updates_the_same_activity(self):
        self.picking._np_apply_status("103", "Refused")
        first = self._activities(self.picking)
        self.picking._np_apply_status("105", "Storage ended")
        after = self._activities(self.picking)
        self.assertEqual(after, first)   # not a second one
        self.assertIn("way back", after.summary)

    def test_destroyed_has_its_own_text(self):
        self.picking._np_apply_status("124", "Destroyed")
        activity = self._activities(self.picking)
        self.assertEqual(len(activity), 1)
        self.assertIn("claim", activity.summary)

    def test_linked_waybill_arrival_is_the_same_topic(self):
        self.picking.np_linked_number = "20450000000888"
        self.picking._np_apply_status("105", "Storage ended")
        self.picking._np_apply_linked_row({"StatusCode": "9", "Status": "Received"})
        self.assertEqual(len(self._activities(self.picking)), 1)
        self.assertEqual(len(self.picking.activity_ids), 1)

    def test_no_activity_for_ordinary_states(self):
        for code in ("7", "101", "106", "9", "10", "3"):
            with self.subTest(code=code):
                picking = self._np_picking()
                picking._np_apply_status(code, "x")
                self.assertFalse(picking.activity_ids)

    def test_assigned_to_the_responsible_user(self):
        user = self.env["res.users"].create({"name": "NP resp", "login": "np_resp_user"})
        self.picking.user_id = user
        self.picking._np_apply_status("103", "x")
        self.assertEqual(self._activities(self.picking).user_id, user)

    def test_closed_when_returned(self):
        self.picking._np_apply_status("103", "x")
        self.picking.np_linked_number = "20450000000888"
        self.picking._np_apply_linked_row({"StatusCode": "9", "Status": "Received"})
        self.assertEqual(len(self.picking.activity_ids), 1)
        self._validate(self._wizard_return(self.picking))
        self.assertEqual(self.picking.np_state, "returned")
        self.assertFalse(self.picking.activity_ids)   # the one to-do is done

    def test_a_new_activity_after_returned_is_not_created(self):
        self.picking._np_apply_status("103", "x")
        self._validate(self._wizard_return(self.picking))
        self.picking._np_apply_status("105", "late code")
        self.assertFalse(self.picking.activity_ids)

    def test_destroyed_activity_stays_open(self):
        """Destroyed is not returnable: nobody closes it by a return, the user marks it done."""
        self.picking._np_apply_status("124", "x")
        self.assertEqual(len(self.picking.activity_ids), 1)
        with self.assertRaises(UserError):
            self.picking.action_np_goods_returned()
