from odoo import _, models
from odoo.exceptions import UserError
from odoo.tools.pdf import merge_pdf

# report_name of the action 'Print Nova Poshta waybill' (report/np_waybill_report.xml)
NP_WAYBILL_REPORT = "delivery_novaposhta_ua.report_np_waybill"


class IrActionsReport(models.Model):
    _inherit = "ir.actions.report"

    def _render_qweb_pdf(self, report_ref, res_ids=None, data=None):
        """'Print Nova Poshta waybill' (gear menu > Print of a transfer): not a QWeb page but the label PDF
        of Nova Poshta (stock.picking._np_label_attachment: downloaded once, kept as an attachment).
        Several transfers: their labels in one PDF."""
        if self._get_report(report_ref).report_name != NP_WAYBILL_REPORT:
            return super()._render_qweb_pdf(report_ref, res_ids=res_ids, data=data)
        pickings = self.env["stock.picking"].browse(res_ids or []).exists()
        if not pickings:
            raise UserError(_("Choose a transfer with a Nova Poshta waybill."))
        labels = [picking._np_label_attachment().raw for picking in pickings]
        return (labels[0] if len(labels) == 1 else merge_pdf(labels)), "pdf"
