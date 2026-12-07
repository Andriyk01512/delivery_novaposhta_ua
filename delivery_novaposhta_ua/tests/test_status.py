from datetime import timedelta
from unittest.mock import patch

from odoo import fields
from odoo.exceptions import UserError
from odoo.tests import TransactionCase, new_test_user, tagged
from odoo.tools import convert_file

from .test_ttn import CALL, NpWaybillCase, _fake_np


class NpStatusCase(NpWaybillCase):
    """Test status codes (test data only) and one validated waybill."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        Map = cls.env["np.status.map"]
        Map.search([("code", "in", ("901", "909"))]).unlink()
        cls.map_transit = Map.create({"code": "901", "description": "test transit", "np_state": "in_transit"})
        cls.map_received = Map.create({"code": " 909 ", "description": "test received", "np_state": "received"})

    def setUp(self):
        super().setUp()
        self.picking = self._confirmed_order().picking_ids
        with patch(CALL, side_effect=_fake_np()):
            self._validate(self.picking)


@tagged("post_install", "-at_install")
class TestNpStatusMap(NpStatusCase):
    """NP StatusCode -> state in Odoo (np.status.map)."""

    def test_install_data(self):
        self.assertEqual(self.env.ref("delivery_novaposhta_ua.np_status_map_1").np_state, "created")

    def test_final_default(self):
        self.assertFalse(self.map_transit.is_final)
        self.assertTrue(self.map_received.is_final)
        self.assertEqual(self.map_received.code, "909")
        self.map_transit.is_final = True   # editable by hand
        self.assertTrue(self.map_transit.is_final)

    def test_known_code(self):
        self.assertTrue(self.picking._np_apply_status(901, "Прямує"))
        self.assertEqual(self.picking.np_state, "in_transit")
        self.assertEqual(self.picking.np_status_code, "901")
        self.assertEqual(self.picking.np_status_text, "Прямує")
        self.assertFalse(self.picking.np_status_final)
        self.assertIn("901", self.picking.message_ids[0].body)
        count = len(self.picking.message_ids)
        self.assertFalse(self.picking._np_apply_status("901", "Прямує"))   # same: no new message
        self.assertEqual(len(self.picking.message_ids), count)
        self.picking._np_apply_status("909", "Отримано")
        self.assertEqual(self.picking.np_state, "received")
        self.assertTrue(self.picking.np_status_final)

    def test_unknown_code_keeps_state(self):
        with self.assertLogs("odoo.addons.delivery_novaposhta_ua.models.stock_picking", "WARNING"):
            self.assertFalse(self.picking._np_apply_status("777", "Щось нове"))
        self.assertEqual(self.picking.np_state, "created")
        self.assertEqual(self.picking.np_status_code, "777")
        self.assertEqual(self.picking.np_status_text, "Щось нове")
        self.assertFalse(self.picking.np_status_final)

    def test_text_is_not_a_key(self):
        self.picking._np_apply_status("777", "test received")
        self.assertEqual(self.picking.np_state, "created")

    def test_cancel_is_final(self):
        with patch(CALL, return_value=[{"Ref": "doc-1"}]):
            self.picking.cancel_shipment()
        self.assertTrue(self.picking.np_status_final)


@tagged("post_install", "-at_install")
class TestNpStatusCron(NpStatusCase):
    """Scheduled status update (TrackingDocument.getStatusDocuments). The API is mocked."""

    def _answer(self, statuses, fail=False):
        """statuses: {number: (code, text)} -> side_effect answering like the emulator."""
        def fake(carrier, model, method, props=None):
            self.assertEqual((model, method), ("TrackingDocument", "getStatusDocuments"))
            if fail:
                raise UserError("Cannot reach Nova Poshta. Check the internet connection.")
            return [{"Number": d["DocumentNumber"], "StatusCode": statuses[d["DocumentNumber"]][0],
                     "Status": statuses[d["DocumentNumber"]][1]}
                    for d in props["Documents"] if d["DocumentNumber"] in statuses]
        return fake

    def test_cron_record(self):
        cron = self.env.ref("delivery_novaposhta_ua.ir_cron_np_update_status")
        self.assertEqual(cron.code, "model._np_cron_update_status()")

    def test_update_by_number_with_phone(self):
        with patch(CALL, side_effect=self._answer({"20450000000001": ("901", "У дорозі")})) as call:
            changed = self.env["stock.picking"]._np_update_status()
        self.assertEqual(changed, 1)
        self.assertEqual(self.picking.np_state, "in_transit")
        doc = call.call_args.args[3]["Documents"][0]
        self.assertEqual(doc, {"DocumentNumber": "20450000000001", "Phone": "380671234567"})
        with patch(CALL, side_effect=self._answer({"20450000000001": ("901", "У дорозі")})):
            self.assertEqual(self.env["stock.picking"]._np_update_status(), 0)   # idempotent

    def test_final_not_polled(self):
        with patch(CALL, side_effect=self._answer({"20450000000001": ("909", "Отримано")})):
            self.env["stock.picking"]._np_update_status()
        self.assertTrue(self.picking.np_status_final)
        with patch(CALL) as call:
            self.env["stock.picking"]._np_update_status()
        call.assert_not_called()

    def test_cancelled_not_polled(self):
        with patch(CALL, return_value=[{"Ref": "doc-1"}]):
            self.picking.cancel_shipment()
        self.assertNotIn(self.picking, self.env["stock.picking"].search(self.picking._np_tracking_domain()))

    def test_network_error_keeps_going(self):
        other_carrier = self.carrier.copy({"name": "NP second"})
        other_carrier.np_api_key_test = "k2"
        second = self._confirmed_order().picking_ids
        with patch(CALL, side_effect=_fake_np()):
            self._validate(second)
        second.carrier_id = other_carrier

        def fake(carrier, model, method, props=None):
            if carrier == self.carrier:
                raise UserError("timeout")
            return [{"Number": "20450000000001", "StatusCode": "901", "Status": "x"}]
        with patch(CALL, side_effect=fake), self.assertLogs(
                "odoo.addons.delivery_novaposhta_ua.models.stock_picking", "WARNING"):
            changed = self.env["stock.picking"]._np_update_status()
        self.assertEqual(changed, 1)
        self.assertEqual(self.picking.np_state, "created")
        self.assertEqual(second.np_state, "in_transit")

    def test_batches(self):
        with patch.object(type(self.env["stock.picking"]), "_np_update_status_batch", autospec=True,
                          return_value=0) as batch, \
                patch("odoo.addons.delivery_novaposhta_ua.models.np_constants.TRACKING_BATCH", 1):
            second = self._confirmed_order().picking_ids
            with patch(CALL, side_effect=_fake_np()):
                self._validate(second)
            self.env["stock.picking"]._np_update_status()
        self.assertEqual(batch.call_count, 2)

    def test_missing_answer_logged(self):
        with patch(CALL, return_value=[]), self.assertLogs(
                "odoo.addons.delivery_novaposhta_ua.models.stock_picking", "WARNING"):
            self.assertEqual(self.env["stock.picking"]._np_update_status(), 0)
        self.assertEqual(self.picking.np_state, "created")


@tagged("post_install", "-at_install")
class TestNpRefreshButton(NpStatusCase):
    """Button 'Update status' on the transfer: one waybill, same code as the scheduled action."""

    def _rows(self, code, text, **extra):
        return [dict({"Number": "20450000000001", "StatusCode": code, "Status": text}, **extra)]

    def _press(self, picking=None):
        picking = picking or self.picking
        return picking.action_np_refresh_status()

    def test_changed(self):
        count = len(self.picking.message_ids)
        with patch(CALL, return_value=self._rows("901", "У дорозі", ScheduledDeliveryDate="2026-11-20 12:00:00")) as call:
            action = self._press()
        self.assertEqual(call.call_args.args[1:3], ("TrackingDocument", "getStatusDocuments"))
        self.assertEqual(self.picking.np_state, "in_transit")
        self.assertEqual(str(self.picking.np_estimated_date), "2026-11-20")
        self.assertTrue(self.picking.np_status_date)
        self.assertEqual(action["tag"], "display_notification")
        self.assertEqual(action["params"]["message"], "Status: У дорозі (code 901)")
        self.assertEqual(len(self.picking.message_ids), count + 1)

    def test_not_changed_no_note(self):
        with patch(CALL, return_value=self._rows("901", "У дорозі")):
            self._press()
        count = len(self.picking.message_ids)
        with patch(CALL, return_value=self._rows("901", "У дорозі")):
            action = self._press()
        self.assertEqual(len(self.picking.message_ids), count)
        self.assertIn("901", action["params"]["message"])

    def test_unknown_code(self):
        with patch(CALL, return_value=self._rows("777", "Щось нове")), self.assertLogs(
                "odoo.addons.delivery_novaposhta_ua.models.stock_picking", "WARNING"):
            action = self._press()
        self.assertEqual(self.picking.np_state, "created")
        self.assertEqual(self.picking.np_status_code, "777")
        self.assertEqual(action["params"]["message"], "Status: Щось нове (code 777)")

    def test_np_error(self):
        with patch(CALL, side_effect=UserError("Nova Poshta: Bad waybill")):
            with self.assertRaises(UserError) as cm:
                self._press()
        self.assertNotIn("test-key", str(cm.exception))
        self.assertEqual(self.picking.np_state, "created")

    def test_no_answer(self):
        with patch(CALL, return_value=[]):
            with self.assertRaises(UserError):
                self._press()

    def test_no_waybill(self):
        self.picking.np_ttn_number = False
        with self.assertRaises(UserError):
            self._press()

    def test_storekeeper_without_key_access(self):
        user = new_test_user(self.env, "np_refresh_stock", groups="stock.group_stock_user")
        picking = self.picking.with_user(user)
        with patch(CALL, return_value=self._rows("901", "У дорозі")):
            picking.action_np_refresh_status()
        self.assertEqual(self.picking.np_state, "in_transit")


@tagged("post_install", "-at_install")
class TestNpStatusMapData(TransactionCase):
    """Initial NP status codes: all present, update keeps administrator edits."""

    # The official table (Nova Poshta API docs): code -> (state, final)
    OFFICIAL = {
        "1": ("created", False), "2": ("cancelled", True), "3": ("not_found", False),
        "4": ("in_transit", False), "41": ("in_transit", False), "5": ("in_transit", False),
        "6": ("in_transit", False), "7": ("at_branch", False), "8": ("at_branch", False),
        "9": ("received", True), "10": ("received", False), "11": ("received", True),
        "12": ("in_transit", False), "15": ("in_transit", False), "101": ("in_transit", False),
        "102": ("refused", False), "103": ("refused", False), "104": ("in_transit", False),
        "105": ("returning", False), "106": ("received", False), "107": ("at_branch", False),
        "111": ("at_branch", False), "112": ("at_branch", False), "124": ("destroyed", True),
    }

    def test_codes_loaded(self):
        maps = {m.code: m for m in self.env["np.status.map"].search([])}
        self.assertTrue(set(self.OFFICIAL) <= set(maps))
        for code, (state, final) in self.OFFICIAL.items():
            with self.subTest(code=code):
                self.assertEqual((maps[code].np_state, maps[code].is_final), (state, final))
        self.assertEqual(self.env.ref("delivery_novaposhta_ua.np_status_map_102").np_state, "refused")

    def test_no_code_means_returned(self):
        """'returned' is set by hand only: no code of the table maps to it."""
        self.assertNotIn("returned", {state for state, _final in self.OFFICIAL.values()})
        self.assertNotIn("returned", self.env["np.status.map"].search([]).mapped("np_state"))

    def test_ten_states(self):
        self.assertEqual(len(self.env["stock.picking"]._fields["np_state"].selection), 10)

    def test_update_keeps_edits_and_no_duplicates(self):
        rec = self.env.ref("delivery_novaposhta_ua.np_status_map_7")
        rec.np_state = "in_transit"
        before = self.env["np.status.map"].search_count([])
        convert_file(self.env, "delivery_novaposhta_ua", "data/np_status_map_data.xml", {}, "update", False)
        self.assertEqual(rec.np_state, "in_transit")
        self.assertEqual(self.env["np.status.map"].search_count([]), before)


@tagged("post_install", "-at_install")
class TestNpStatusMessageLang(NpStatusCase):
    """The status note is written in the language of the responsible user, not of OdooBot."""

    def _last_body(self):
        return self.picking.message_ids[0].body

    def test_lang_of_responsible_user(self):
        self.env["res.lang"]._activate_lang("uk_UA")
        self.picking.user_id = self.env["res.users"].create({
            "name": "NP lang user", "login": "np_lang_user", "lang": "uk_UA"})
        self.picking.with_user(self.env.ref("base.user_root"))._np_apply_status("901", "Прямує")
        self.assertIn("Статус ТТН", self._last_body())

    def test_lang_fallback_company_partner(self):
        self.env["res.lang"]._activate_lang("uk_UA")
        self.picking.user_id = False
        self.picking.company_id.partner_id.lang = "uk_UA"
        self.picking._np_apply_status("901", "Прямує")
        self.assertIn("Статус ТТН", self._last_body())

    def test_lang_fallback_default(self):
        self.picking.user_id = False
        self.picking.company_id.partner_id.lang = False
        self.assertTrue(self.picking._np_message_lang())


@tagged("post_install", "-at_install")
class TestNpStatusFinalRules(NpStatusCase):
    """Final flag rules: cash on delivery waits for code 11."""

    def _cod_picking(self):
        picking = self._confirmed_order(cod=True).picking_ids
        with patch(CALL, side_effect=_fake_np()):
            self._validate(picking)
        return picking

    def test_received_without_cod_is_final(self):
        self.picking._np_apply_status("9", "Відправлення отримано")
        self.assertEqual(self.picking.np_state, "received")
        self.assertTrue(self.picking.np_status_final)

    def test_received_with_cod_waits_for_money(self):
        picking = self._cod_picking()
        for code in ("9", "10", "106"):
            picking._np_apply_status(code, "x")
            self.assertEqual(picking.np_state, "received")
            self.assertFalse(picking.np_status_final, code)
        picking._np_apply_status("11", "x")
        self.assertTrue(picking.np_status_final)

    def test_cod_from_snapshot_not_from_order(self):
        """COD switched on in the order after the waybill: the waybill (snapshot) has none."""
        self.picking.sale_id.np_cod = True
        self.assertFalse(self.picking._np_has_cod())
        self.picking._np_apply_status("9", "Відправлення отримано")
        self.assertTrue(self.picking.np_status_final)
        self.assertEqual(self.picking.np_cod_state, "none")

    def test_cod_off_in_order_still_waits_for_money(self):
        picking = self._cod_picking()
        picking.sale_id.np_cod = False
        self.assertTrue(picking._np_has_cod())
        picking._np_apply_status("9", "x")
        self.assertFalse(picking.np_status_final)
        self.assertEqual(picking.np_cod_state, "pending")

    def test_cod_without_snapshot_falls_back_to_order(self):
        """Waybills created before 19.0.1.17.0 have no snapshot: the order decides, as before."""
        self.picking.np_doc_payload = False
        self.picking.sale_id.np_cod = True
        self.assertTrue(self.picking._np_has_cod())
        self.picking._np_apply_status("9", "x")
        self.assertFalse(self.picking.np_status_final)
        self.assertEqual(self.picking.np_cod_state, "pending")
        self.picking.sale_id.np_cod = False
        self.assertFalse(self.picking._np_has_cod())

    def test_106_is_not_final_without_cod(self):
        self.picking._np_apply_status("106", "Одержано і створено ЕН зворотної доставки")
        self.assertEqual(self.picking.np_state, "received")
        self.assertFalse(self.picking.np_status_final)

    def test_105_returning_and_polled(self):
        self.picking._np_apply_status("105", "Припинено зберігання")
        self.assertEqual(self.picking.np_state, "returning")
        self.assertFalse(self.picking.np_status_final)
        self.assertIn(self.picking, self.env["stock.picking"].search(self.picking._np_tracking_domain()))

    def test_destroyed_and_not_found(self):
        self.picking._np_apply_status("3", "Номер не знайдено")
        self.assertEqual((self.picking.np_state, self.picking.np_status_final), ("not_found", False))
        self.picking._np_apply_status("124", "Знищено")
        self.assertEqual((self.picking.np_state, self.picking.np_status_final), ("destroyed", True))

    def test_status_changed_only_with_code(self):
        self.assertTrue(self.picking.np_status_changed)   # set when the waybill was created
        old = fields.Datetime.now() - timedelta(days=3)
        self.picking.np_status_changed = old
        self.picking._np_apply_status("901", "a")
        self.assertGreater(self.picking.np_status_changed, old)
        self.picking.np_status_changed = old
        self.picking._np_apply_status("901", "a")   # same code (a poll): the date stays
        self.assertEqual(self.picking.np_status_changed, old)


@tagged("post_install", "-at_install")
class TestNpPollLimit(NpStatusCase):
    """Waybills without a new status code are polled only poll_max_days (ir.config_parameter)."""

    def _polled(self):
        return self.picking in self.env["stock.picking"].search(self.picking._np_tracking_domain())

    def _age(self, days):
        self.picking.np_status_changed = fields.Datetime.now() - timedelta(days=days)

    def test_default_60_days(self):
        self.env["ir.config_parameter"].sudo().search(
            [("key", "=", "delivery_novaposhta_ua.poll_max_days")]).unlink()
        self._age(59)
        self.assertTrue(self._polled())
        self._age(61)
        self.assertFalse(self._polled())

    def test_parameter(self):
        self.env["ir.config_parameter"].sudo().set_param("delivery_novaposhta_ua.poll_max_days", "10")
        self._age(9)
        self.assertTrue(self._polled())
        self._age(11)
        self.assertFalse(self._polled())

    def test_empty_changed_date_uses_creation_date(self):
        """No np_status_changed: the creation date counts, so the waybill still expires."""
        self.env["ir.config_parameter"].sudo().set_param("delivery_novaposhta_ua.poll_max_days", "10")
        self.picking.np_status_changed = False
        self.assertTrue(self._polled())   # just created
        self.env.cr.execute("UPDATE stock_picking SET create_date = now() - interval '11 days' WHERE id = %s",
                            (self.picking.id,))
        self.picking.invalidate_recordset()
        self.assertFalse(self._polled())

    def test_zero_is_no_limit(self):
        self.env["ir.config_parameter"].sudo().set_param("delivery_novaposhta_ua.poll_max_days", "0")
        self._age(1000)
        self.assertTrue(self._polled())

    def test_wrong_value_gives_default(self):
        self.env["ir.config_parameter"].sudo().set_param("delivery_novaposhta_ua.poll_max_days", "abc")
        self._age(61)
        self.assertFalse(self._polled())

    def test_button_ignores_limit(self):
        self._age(1000)
        self.env["ir.config_parameter"].sudo().set_param("delivery_novaposhta_ua.poll_max_days", "1")
        answer = [{"Number": self.picking.np_ttn_number, "StatusCode": "7", "Status": "x"}]
        with patch(CALL, return_value=answer):
            self.picking.action_np_refresh_status()
        self.assertEqual(self.picking.np_state, "at_branch")


@tagged("post_install", "-at_install")
class TestNpCodState(NpStatusCase):
    """Cash on delivery indicator (np_cod_state): derived from the code and the state."""

    def _picking(self, cod):
        picking = self._confirmed_order(cod=cod).picking_ids
        with patch(CALL, side_effect=_fake_np()):
            self._validate(picking)
        return picking

    def test_created_without_cod(self):
        self.assertEqual(self.picking.np_cod_state, "none")

    def test_created_with_cod(self):
        self.assertEqual(self._picking(True).np_cod_state, "pending")

    def test_table(self):
        """(code, cod) -> indicator."""
        cases = [
            ("7", True, "pending"), ("9", True, "pending"), ("10", True, "pending"),
            ("106", True, "pending"), ("11", True, "transferred"),
            ("102", True, "not_received"), ("103", True, "not_received"), ("105", True, "not_received"),
            ("124", True, "not_received"), ("2", True, "none"),
            ("11", False, "none"), ("9", False, "none"), ("103", False, "none"),
        ]
        for code, cod, expected in cases:
            with self.subTest(code=code, cod=cod):
                picking = self._picking(cod)
                picking._np_apply_status(code, "x")
                self.assertEqual(picking.np_cod_state, expected)

    def test_returned_by_hand_is_not_received(self):
        picking = self._picking(True)
        picking.np_state = "returned"
        self.assertEqual(picking._np_cod_state_now(), "not_received")

    def test_money_transfer_fields_are_stored_as_sent(self):
        picking = self._picking(True)
        picking._np_apply_status_row({"StatusCode": "10", "Status": "x",
                                      "LastTransactionStatusGM": "Some status", "LastAmountTransferGM": "745.50"})
        self.assertEqual(picking.np_cod_gm_status, "Some status")
        self.assertEqual(picking.np_cod_gm_amount, 745.5)
        self.assertEqual(picking.np_cod_state, "pending")   # the text is not interpreted

    def test_empty_money_transfer_fields(self):
        """Empty fields: the state comes from the code only; an empty value does not erase."""
        picking = self._picking(True)
        picking._np_apply_status_row({"StatusCode": "10", "Status": "x",
                                      "LastTransactionStatusGM": "Some status", "LastAmountTransferGM": "745.50"})
        picking._np_apply_status_row({"StatusCode": "11", "Status": "y",
                                      "LastTransactionStatusGM": "", "LastAmountTransferGM": ""})
        self.assertEqual(picking.np_cod_state, "transferred")
        self.assertEqual(picking.np_cod_gm_status, "Some status")
        self.assertEqual(picking.np_cod_gm_amount, 745.5)

    def test_bad_amount_is_ignored(self):
        picking = self._picking(True)
        picking._np_apply_status_row({"StatusCode": "10", "Status": "x", "LastAmountTransferGM": "abc"})
        self.assertEqual(picking.np_cod_gm_amount, 0.0)

    def test_cancel_clears_indicator(self):
        picking = self._picking(True)
        with patch(CALL, return_value=[{"Ref": "doc-1"}]):
            picking.cancel_shipment()
        self.assertEqual(picking.np_cod_state, "none")

    def test_new_waybill_resets_money_transfer(self):
        picking = self._picking(True)
        picking.write({"np_cod_gm_status": "old", "np_cod_gm_amount": 5.0})
        with patch(CALL, return_value=[{"Ref": "doc-1"}]):
            picking.cancel_shipment()
        with patch(CALL, side_effect=_fake_np()):
            picking.send_to_shipper()
        self.assertFalse(picking.np_cod_gm_status)
        self.assertEqual(picking.np_cod_gm_amount, 0.0)
        self.assertEqual(picking.np_cod_state, "pending")

    def test_order_shows_indicator(self):
        picking = self._picking(True)
        picking._np_apply_status("11", "x")
        self.assertEqual(picking.sale_id.np_cod_state, "transferred")


@tagged("post_install", "-at_install")
class TestNpLinkedWaybill(NpStatusCase):
    """Linked waybill (RedeliveryNum, LastCreatedOnTheBasis*): stored, shown, tracked in the same
    request. The linked waybill never breaks the update of the main one."""

    LOGGER = "odoo.addons.delivery_novaposhta_ua.models.stock_picking"

    def setUp(self):
        super().setUp()
        self.carrier.np_sender_phone = "+380501112233"
        self.number = self.picking.np_ttn_number

    def _main_row(self, **extra):
        row = {"Number": self.number, "StatusCode": "7", "Status": "At the branch",
               "RedeliveryNum": "20450000000777", "LastCreatedOnTheBasisNumber": "20450000000888",
               "LastCreatedOnTheBasisDocumentType": "Redirecting"}
        row.update(extra)
        return row

    def _store(self, **extra):
        self.picking._np_apply_status_row(self._main_row(**extra))

    def _notes(self):
        return [m.body for m in self.picking.message_ids if "Linked" in str(m.body) or "Пов" in str(m.body)]

    # -- storing and showing
    def test_numbers_are_stored_with_one_note(self):
        self._store()
        self.assertEqual(self.picking.np_redelivery_number, "20450000000777")
        self.assertEqual(self.picking.np_linked_number, "20450000000888")
        self.assertEqual(self.picking.np_linked_type, "Redirecting")
        self.assertEqual(len(self._notes()), 1)
        self.assertIn("20450000000777", self._notes()[0])
        self._store()   # the same answer: no second note
        self.assertEqual(len(self._notes()), 1)

    def test_empty_values_do_not_erase(self):
        self._store()
        self._store(RedeliveryNum="", LastCreatedOnTheBasisNumber="", LastCreatedOnTheBasisDocumentType="")
        self.assertEqual(self.picking.np_redelivery_number, "20450000000777")
        self.assertEqual(self.picking.np_linked_number, "20450000000888")
        self.assertEqual(self.picking.np_linked_type, "Redirecting")

    def test_no_numbers_nothing_stored(self):
        self._store(RedeliveryNum="", LastCreatedOnTheBasisNumber="", LastCreatedOnTheBasisDocumentType="")
        self.assertFalse(self.picking.np_redelivery_number or self.picking.np_linked_number)
        self.assertFalse(self._notes())

    def test_tracking_links(self):
        self._store()
        self.assertEqual(self.picking.np_redelivery_url, "https://novaposhta.ua/tracking/20450000000777")
        self.assertEqual(self.picking.np_linked_url, "https://novaposhta.ua/tracking/20450000000888")
        self.picking.np_redelivery_number = False
        self.assertFalse(self.picking.np_redelivery_url)

    def test_new_linked_number_resets_its_status(self):
        self._store()
        self.picking._np_apply_linked_row({"StatusCode": "9", "Status": "Received"})
        self.assertTrue(self.picking.np_linked_final)
        self._store(LastCreatedOnTheBasisNumber="20450000000999")
        self.assertFalse(self.picking.np_linked_status_code)
        self.assertFalse(self.picking.np_linked_final)

    def test_no_forbidden_word_in_labels(self):
        """The interface does not call the linked waybill a return (it is not known yet)."""
        fields_ = self.env["stock.picking"]._fields
        for name in ("np_redelivery_number", "np_linked_number", "np_linked_type",
                     "np_linked_status_text", "np_linked_status_code"):
            self.assertNotIn("return", fields_[name].string.lower())

    # -- the same request
    def test_linked_goes_into_the_same_request(self):
        self._store()
        calls = []

        def fake(carrier, model, method, props=None):
            calls.append(props["Documents"])
            return [{"Number": self.number, "StatusCode": "7", "Status": "x"},
                    {"Number": "20450000000888", "StatusCode": "5", "Status": "On the way"}]
        with patch(CALL, side_effect=fake):
            self.env["stock.picking"]._np_update_status()
        self.assertEqual(len(calls), 1)
        self.assertEqual([d["DocumentNumber"] for d in calls[0]], [self.number, "20450000000888"])
        self.assertEqual(calls[0][0]["Phone"], self.picking._np_tracking_phone())
        self.assertEqual(calls[0][1]["Phone"], "380501112233")   # sender phone (assumption, see NOTES)
        self.assertEqual(self.picking.np_linked_status_code, "5")
        self.assertEqual(self.picking.np_linked_status_text, "On the way")
        self.assertFalse(self.picking.np_linked_final)

    def test_linked_equal_to_own_number_is_not_asked_twice(self):
        self._store(LastCreatedOnTheBasisNumber=self.number, RedeliveryNum="")
        self.assertFalse(self.picking._np_linked_to_poll())

    def test_linked_final_is_not_asked(self):
        self._store()
        self.picking._np_apply_linked_row({"StatusCode": "9", "Status": "Received"})
        self.assertTrue(self.picking.np_linked_final)
        self.assertFalse(self.picking._np_linked_to_poll())
        with patch(CALL, return_value=[{"Number": self.number, "StatusCode": "7", "Status": "x"}]) as call:
            self.picking._np_fetch_status_rows(self.carrier)
        self.assertEqual(len(call.call_args.args[3]["Documents"]), 1)

    def test_final_main_is_polled_while_linked_is_not_final(self):
        self._store()
        self.picking._np_apply_status("11", "Money paid out")   # final (no cash on delivery: 11 is received)
        self.picking.np_status_final = True
        domain = self.picking._np_tracking_domain()
        self.assertIn(self.picking, self.env["stock.picking"].search(domain))   # linked still open
        self.picking.np_linked_final = True
        self.assertNotIn(self.picking, self.env["stock.picking"].search(domain))

    def test_no_linked_final_main_is_not_polled(self):
        self.picking.np_status_final = True
        self.assertNotIn(self.picking, self.env["stock.picking"].search(self.picking._np_tracking_domain()))

    def test_batches_count_documents(self):
        pickings = self.picking
        for _i in range(2):
            other = self._confirmed_order().picking_ids
            with patch(CALL, side_effect=_fake_np()):
                self._validate(other)
            pickings |= other
        for picking in pickings:
            picking.np_linked_number = "L%s" % picking.id
        with patch("odoo.addons.delivery_novaposhta_ua.models.np_constants.TRACKING_BATCH", 4):
            batches = pickings._np_split_batches()
        self.assertEqual([len(b) for b in batches], [2, 1])   # 2 + 2 documents, then 2
        pickings.np_linked_number = False
        with patch("odoo.addons.delivery_novaposhta_ua.models.np_constants.TRACKING_BATCH", 4):
            self.assertEqual([len(b) for b in pickings._np_split_batches()], [3])

    # -- the linked waybill never breaks the main one
    def test_no_row_for_linked_main_is_updated(self):
        self._store()
        answer = [{"Number": self.number, "StatusCode": "101", "Status": "Going"}]
        with patch(CALL, return_value=answer), self.assertLogs(self.LOGGER, "WARNING") as logs:
            self.env["stock.picking"]._np_update_status()
        self.assertEqual(self.picking.np_status_code, "101")
        self.assertEqual(self.picking.np_state, "in_transit")
        self.assertFalse(self.picking.np_linked_status_code)
        self.assertTrue(any("no answer for linked waybill" in line for line in logs.output))

    def test_error_in_answer_with_linked_main_is_still_updated(self):
        """NP rejects the request that has the linked waybill: the main one is asked again alone."""
        self._store()
        calls = []

        def fake(carrier, model, method, props=None):
            calls.append([d["DocumentNumber"] for d in props["Documents"]])
            if len(props["Documents"]) > 1:
                raise UserError("Document number is not valid")
            return [{"Number": self.number, "StatusCode": "101", "Status": "Going"}]
        with patch(CALL, side_effect=fake), self.assertLogs(self.LOGGER, "WARNING") as logs:
            self.env["stock.picking"]._np_update_status()
        self.assertEqual(calls, [[self.number, "20450000000888"], [self.number]])
        self.assertEqual(self.picking.np_status_code, "101")
        self.assertTrue(any("linked waybills failed" in line for line in logs.output))

    def test_error_without_linked_is_not_hidden(self):
        """An error of the request without linked waybills is the old behaviour (batch WARNING)."""
        with patch(CALL, side_effect=UserError("boom")), self.assertLogs(self.LOGGER, "WARNING"):
            self.assertEqual(self.env["stock.picking"]._np_update_status(), 0)
        with patch(CALL, side_effect=UserError("boom")), self.assertRaises(UserError):
            self.picking._np_fetch_status_rows(self.carrier)

    def test_both_requests_fail(self):
        self._store()
        with patch(CALL, side_effect=UserError("boom")) as call:
            with self.assertLogs(self.LOGGER, "WARNING"):
                self.assertEqual(self.env["stock.picking"]._np_update_status(), 0)
        self.assertEqual(call.call_count, 2)

    def test_bad_linked_row_main_is_updated(self):
        self._store()
        answer = [{"Number": self.number, "StatusCode": "101", "Status": "Going"},
                  {"Number": "20450000000888", "StatusCode": "", "Status": ""}]
        with patch(CALL, return_value=answer), self.assertLogs(self.LOGGER, "WARNING") as logs:
            self.env["stock.picking"]._np_update_status()
        self.assertEqual(self.picking.np_status_code, "101")
        self.assertFalse(self.picking.np_linked_status_code)
        self.assertTrue(any("no status code" in line for line in logs.output))

    def test_linked_row_that_breaks_storing(self):
        self._store()
        answer = [{"Number": self.number, "StatusCode": "101", "Status": "Going"},
                  {"Number": "20450000000888", "StatusCode": "5", "Status": "x"}]
        with patch(CALL, return_value=answer), \
                patch.object(type(self.picking), "_np_apply_linked_row", side_effect=ValueError("bad")), \
                self.assertLogs(self.LOGGER, "WARNING") as logs:
            self.env["stock.picking"]._np_update_status()
        self.assertEqual(self.picking.np_status_code, "101")
        self.assertTrue(any("cannot store linked waybill" in line for line in logs.output))

    # -- status of the linked waybill
    def test_linked_status_final_by_map_and_one_note(self):
        self._store()
        self.picking._np_apply_linked_row({"StatusCode": "5", "Status": "On the way"})
        self.assertFalse(self.picking.np_linked_final)
        self.picking._np_apply_linked_row({"StatusCode": "9", "Status": "Received"})
        self.assertTrue(self.picking.np_linked_final)
        count = len(self._notes())
        self.picking._np_apply_linked_row({"StatusCode": "9", "Status": "Received"})
        self.assertEqual(len(self._notes()), count)

    def test_received_linked_while_refused_gives_hint_and_one_activity(self):
        self._store()
        self.picking._np_apply_status("103", "Refused")
        self.assertEqual(len(self.picking.activity_ids), 1)   # the refusal itself: one to-do
        self.picking._np_apply_linked_row({"StatusCode": "5", "Status": "On the way"})
        self.assertFalse(self.picking.np_linked_arrived)
        self.assertEqual(len(self.picking.activity_ids), 1)
        self.picking._np_apply_linked_row({"StatusCode": "9", "Status": "Received"})
        self.assertTrue(self.picking.np_linked_arrived)
        self.assertEqual(len(self.picking.activity_ids), 1)   # same topic: the text is updated, not a second one
        self.assertIn("linked waybill", self.picking.activity_ids.summary.lower())
        self.assertNotIn("return", self.picking.activity_ids.summary.lower())
        self.picking._np_apply_linked_row({"StatusCode": "10", "Status": "Received, money"})   # still received
        self.assertEqual(len(self.picking.activity_ids), 1)

    def test_received_linked_while_in_transit_no_activity(self):
        """Nothing is concluded about the parcel: no refusal, no hint, no activity."""
        self._store()
        self.picking._np_apply_linked_row({"StatusCode": "9", "Status": "Received"})
        self.assertFalse(self.picking.np_linked_arrived)
        self.assertFalse(self.picking.activity_ids)

    def test_linked_never_sets_returned(self):
        self._store()
        self.picking._np_apply_status("105", "Storage ended")
        self.picking._np_apply_linked_row({"StatusCode": "9", "Status": "Received"})
        self.assertEqual(self.picking.np_state, "returning")

    def test_button_updates_linked_too(self):
        self._store()
        answer = [{"Number": self.number, "StatusCode": "7", "Status": "x"},
                  {"Number": "20450000000888", "StatusCode": "5", "Status": "On the way"}]
        with patch(CALL, return_value=answer):
            self.picking.action_np_refresh_status()
        self.assertEqual(self.picking.np_linked_status_code, "5")
