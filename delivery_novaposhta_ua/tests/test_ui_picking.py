"""Transfer of a Nova Poshta waybill (frontend step 2): the block 'Shipping information', the header and
the report 'Print Nova Poshta waybill' in the gear menu > Print. The API is mocked."""
import io
from unittest.mock import patch

from lxml import etree

from odoo.tests import tagged
from odoo.tools.pdf import PdfFileReader, PdfFileWriter

from .test_ttn import CALL, GET, SECRET, NpWaybillCase, _Resp, _fake_np

REPORT = "delivery_novaposhta_ua.action_report_np_waybill"


def _pdf(pages=1):
    writer = PdfFileWriter()
    for _i in range(pages):
        writer.addBlankPage(100, 100)
    stream = io.BytesIO()
    writer.write(stream)
    return stream.getvalue()


@tagged("post_install", "-at_install")
class TestNpPickingView(NpWaybillCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        arch = cls.env["stock.picking"].get_view(
            cls.env.ref("stock_delivery.view_picking_withcarrier_out_form").id)["arch"]
        cls.arch = etree.fromstring(arch)

    def test_header_buttons(self):
        header = self.arch.xpath("//header")[0]
        names = [b.get("name") for b in header.iter("button")]
        self.assertNotIn("action_np_print_label", names)      # in the gear menu > Print now
        self.assertNotIn("cancel_shipment", names)            # the link 'Cancel' at the number
        for name in ("action_np_refresh_status", "action_np_open_price_window"):
            self.assertIn(name, names)

    def test_removed_rows(self):
        group = self.arch.xpath("//group[@name='carrier_data']")[0]
        shown = {f.get("name") for f in group.iter("field") if f.get("invisible") not in ("1", "True")}
        for name in ("np_ttn_number", "carrier_price", "np_cost_payer_note"):
            self.assertNotIn(name, shown)
        self.assertNotIn("np_cost_payer_note", self.env["stock.picking"]._fields)
        self.assertNotIn("NP amounts are the price of Nova Poshta", etree.tostring(group, encoding="unicode"))
        # 'Weight in the waybill' is in the named group of the core
        self.assertTrue(group.xpath(".//field[@name='np_doc_weight']"))

    def test_tracking_number_copy_and_cancel_link(self):
        tracking = self.arch.xpath("//div[@name='tracking']")[0]
        copy = tracking.xpath("./field[@name='carrier_tracking_ref'][@widget='CopyClipboardChar']")
        self.assertEqual(len(copy), 1)
        self.assertEqual(copy[0].get("invisible"), "delivery_type != 'novaposhta'")
        plain = tracking.xpath("./field[@name='carrier_tracking_ref'][not(@widget)]")[0]
        self.assertEqual(plain.get("invisible"), "delivery_type == 'novaposhta'")
        links = tracking.xpath("./button[@name='cancel_shipment']")
        self.assertEqual(len(links), 2)
        core = [b for b in links if "Cancelling a delivery" in (b.get("confirm") or "")][0]
        self.assertIn("'novaposhta'", core.get("invisible"))
        ours = [b for b in links if b is not core][0]
        self.assertIn("Nova Poshta waybill will be deleted", ours.get("confirm"))
        self.assertEqual(ours.get("class"), "oe_link")


@tagged("post_install", "-at_install")
class TestNpWaybillReport(NpWaybillCase):

    def setUp(self):
        super().setUp()
        self.carrier.np_api_key_test = SECRET
        self.report = self.env.ref(REPORT)
        self.picking = self._shipped()

    def _shipped(self):
        picking = self._confirmed_order().picking_ids
        with patch(CALL, side_effect=_fake_np()):
            self._validate(picking)
        self.assertTrue(picking.np_ttn_number)
        return picking

    def _valid(self, pickings):
        return self.report.get_valid_action_reports("stock.picking", pickings.ids)   # the client calls it on its reports

    def test_in_the_print_menu_of_a_waybill_only(self):
        self.assertEqual(self.report.binding_model_id.model, "stock.picking")
        self.assertEqual(self.report.binding_type, "report")
        self.assertIn(self.report.id, self._valid(self.picking))
        no_waybill = self._confirmed_order().picking_ids
        self.assertNotIn(self.report.id, self._valid(no_waybill))
        self.picking.np_state = "cancelled"                    # deleted by Nova Poshta
        self.assertNotIn(self.report.id, self._valid(self.picking))

    def test_renders_the_label_of_nova_poshta(self):
        label = _pdf()
        with patch(GET, return_value=_Resp(label)) as get:
            content, kind = self.env["ir.actions.report"]._render_qweb_pdf(REPORT, self.picking.ids)
        self.assertEqual((content, kind), (label, "pdf"))
        get.assert_called_once()
        with patch(GET) as get:                                # attached: no second download
            content, _kind = self.env["ir.actions.report"]._render_qweb_pdf(REPORT, self.picking.ids)
        get.assert_not_called()
        self.assertEqual(content, label)
        self.assertNotIn(SECRET, " ".join(self.picking.message_ids.mapped("body")))

    def test_several_transfers_in_one_pdf(self):
        other = self._shipped()
        with patch(GET, side_effect=[_Resp(_pdf(1)), _Resp(_pdf(2))]):
            content, _kind = self.env["ir.actions.report"]._render_qweb_pdf(
                REPORT, (self.picking | other).ids)
        self.assertEqual(len(PdfFileReader(io.BytesIO(content)).pages), 3)

    def test_other_reports_unchanged(self):
        with patch(GET) as get:
            content, kind = self.env["ir.actions.report"]._render_qweb_pdf(
                "stock.action_report_delivery", self.picking.ids)
        get.assert_not_called()
        self.assertIn(kind, ("pdf", "html"))     # in test mode Odoo renders HTML instead of a PDF
        self.assertTrue(content)
