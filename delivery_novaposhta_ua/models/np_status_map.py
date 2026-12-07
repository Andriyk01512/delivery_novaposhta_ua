from odoo import api, fields, models

from . import np_constants as const


class NpStatusMap(models.Model):
    """Nova Poshta StatusCode -> parcel state in Odoo. Editable by the stock manager.

    Codes come from the NP documentation (TrackingDocument.getStatusDocuments); matching is by
    code, never by the status text (texts differ between the emulator and production).
    """
    _name = "np.status.map"
    _description = "Nova Poshta status code"
    _order = "sequence, id"
    _rec_name = "code"

    sequence = fields.Integer(default=10)
    code = fields.Char(string="NP status code", required=True)
    description = fields.Char(string="NP description", help="Meaning of the code (for people, not used for matching).")
    np_state = fields.Selection(const.NP_STATES, string="Status in Odoo", required=True)
    is_final = fields.Boolean(
        string="Final", compute="_compute_is_final", store=True, readonly=False,
        help="Waybills with a final status are no longer checked by the scheduled status update.")

    _code_unique = models.Constraint("unique(code)", "This NP status code is already mapped.")

    @api.depends("np_state")
    def _compute_is_final(self):
        for rec in self:
            rec.is_final = rec.np_state in const.NP_FINAL_STATES

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get("code"):
                vals["code"] = vals["code"].strip()
        return super().create(vals_list)

    def write(self, vals):
        if vals.get("code"):
            vals["code"] = vals["code"].strip()
        return super().write(vals)
