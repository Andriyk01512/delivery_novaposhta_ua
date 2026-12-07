from odoo import _, api, fields, models
from odoo.exceptions import ValidationError


class NpCargoDetailMixin(models.AbstractModel):
    """One row of the table 'Tires and wheels': a kind of the NP directory (Common.getTiresWheelsList) and
    the quantity. The rows of the waybill go to CargoDetails (Nova Poshta API docs).
    Shared by the order and the window.

    The rows are plain values for the program too (_np_values / sale.order._np_cargo_detail_write_vals,
    choose.delivery.carrier._np_cargo_detail_rows_vals): they can be built from the lines of an order."""
    _name = "np.cargo.detail.mixin"
    _description = "Nova Poshta tires and wheels row"
    _order = "sequence, id"

    sequence = fields.Integer(default=100)
    np_tires_wheels_id = fields.Many2one("np.tires.wheels", string="Kind")
    np_amount = fields.Integer(string="Quantity, pcs", default=1)

    @api.constrains("np_amount")
    def _check_np_amount(self):
        if any(row.np_amount < 0 for row in self):
            raise ValidationError(_("Cargo quantity cannot be negative."))

    def _np_is_complete(self):
        """A kind is chosen and the quantity is above zero: the row goes to CargoDetails."""
        self.ensure_one()
        return bool(self.np_tires_wheels_id) and self.np_amount > 0

    def _np_values(self):
        """The row as plain values: {"kind": np.tires.wheels, "amount": int}."""
        self.ensure_one()
        return {"kind": self.np_tires_wheels_id, "amount": self.np_amount}


class SaleOrderNpCargoDetail(models.Model):
    _name = "sale.order.np.cargo.detail"
    _inherit = ["np.cargo.detail.mixin"]
    _description = "Nova Poshta tires and wheels of a sales order"

    order_id = fields.Many2one("sale.order", required=True, ondelete="cascade", index=True)


class ChooseDeliveryCarrierNpCargoDetail(models.TransientModel):
    """A row of the table 'Tires and wheels' of the shipping window (copied to the order on 'Add')."""
    _name = "choose.delivery.carrier.np.cargo.detail"
    _inherit = ["np.cargo.detail.mixin"]
    _description = "Nova Poshta tires and wheels in the shipping window"

    wizard_id = fields.Many2one("choose.delivery.carrier", required=True, ondelete="cascade")
