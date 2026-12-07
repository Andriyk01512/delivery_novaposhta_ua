from odoo import api, fields, models


class NpHintsMixin(models.AbstractModel):
    """'Show hints' for the views: blue Nova Poshta hints are hidden when it is off.

    The value is the one of the record's Nova Poshta delivery method (order, window, transfer). Without
    such a method (product, category, customer, another carrier) the hints are hidden only when every
    active Nova Poshta method of the company has it off.
    """
    _name = "np.hints.mixin"
    _description = "Nova Poshta hints setting"

    np_show_hints = fields.Boolean(string="Show hints", compute="_compute_np_show_hints", compute_sudo=True)

    @api.depends(lambda self: self._np_hints_depends())
    @api.depends_context("company")
    def _compute_np_show_hints(self):
        by_company = {}
        for record in self:
            carrier = record.carrier_id if "carrier_id" in record._fields else False
            if carrier and carrier.delivery_type == "novaposhta":
                record.np_show_hints = carrier.np_show_hints
                continue
            # no company on the record (or no such field, as a product category): the current one
            company = (record.company_id if "company_id" in record._fields else False) or self.env.company
            if company not in by_company:
                by_company[company] = self._np_company_shows_hints(company)
            record.np_show_hints = by_company[company]

    def _np_hints_depends(self):
        names = []
        if "carrier_id" in self._fields:
            names += ["carrier_id.delivery_type", "carrier_id.np_show_hints"]
        if "company_id" in self._fields:
            names.append("company_id")
        return names

    @api.model
    def _np_company_shows_hints(self, company):
        """True when any active Nova Poshta method of `company` (or of no company) shows hints, or there
        is none."""
        carriers = self.env["delivery.carrier"].sudo().search([
            ("delivery_type", "=", "novaposhta"), ("active", "=", True),
            ("company_id", "in", (False, company.id))])
        return not carriers or any(carriers.mapped("np_show_hints"))
