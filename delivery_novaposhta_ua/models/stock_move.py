from odoo import models


class StockMove(models.Model):
    _inherit = "stock.move"

    def write(self, vals):
        # The NP delivery time written to commitment_date says when the customer gets the parcel, not
        # by when to ship: sale_stock must not move the deadlines of the transfers (a backorder would
        # get the time of a parcel already gone).
        if self.env.context.get("np_keep_move_deadline") and "date_deadline" in vals:
            vals = {name: value for name, value in vals.items() if name != "date_deadline"}
        return super().write(vals)
