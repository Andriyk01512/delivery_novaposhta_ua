from odoo import api, fields, models, _

from . import np_constants as const
from . import np_utils


class NpSeatMixin(models.AbstractModel):
    """One place (seat) of a waybill: box, size in cm, weights. Shared by the order and the window.

    Weights are in the weight unit of the database (as the weights of the order). The goods inside
    are only shown and checked; the manager changes the box, the size and the weight of a place,
    never its goods. A place added by hand has no goods (is_manual)."""
    _name = "np.seat.mixin"
    _description = "Nova Poshta place"
    _order = "sequence, id"

    sequence = fields.Integer(default=100)
    np_packaging_kind = fields.Selection(const.PACKAGING_KINDS, string="Packaging", default="own")
    np_package_type_id = fields.Many2one("stock.package.type", string="Box")
    np_length_cm = fields.Float(string="Length, cm", digits=(16, 1))
    np_width_cm = fields.Float(string="Width, cm", digits=(16, 1))
    np_height_cm = fields.Float(string="Height, cm", digits=(16, 1))
    np_goods_weight = fields.Float(string="Goods weight")
    np_box_weight = fields.Float(string="Box weight")
    np_weight = fields.Float(string="Weight")
    np_volume = fields.Float(string="Volume, m³", digits=(16, 4), compute="_compute_np_volume")
    np_is_manual = fields.Boolean(string="Added by hand", default=True)
    np_contents_text = fields.Char(string="What is inside", compute="_compute_np_contents_text")

    @api.depends("np_length_cm", "np_width_cm", "np_height_cm")
    def _compute_np_volume(self):
        for seat in self:
            seat.np_volume = round(seat.np_length_cm * seat.np_width_cm * seat.np_height_cm / 1_000_000, 6)

    def _np_contents(self):
        """{product.product: qty} of the goods of this place (empty for a place added by hand)."""
        raise NotImplementedError

    def _compute_np_contents_text(self):
        for seat in self:
            parts = ["%s × %s" % (product.display_name, np_utils.format_number(self.env, qty, 3, strip=True))
                     for product, qty in seat._np_contents().items()]
            seat.np_contents_text = ", ".join(parts) or (_("Added by hand") if seat.np_is_manual else False)

    def _np_dims_cm(self):
        self.ensure_one()
        return [self.np_length_cm, self.np_width_cm, self.np_height_cm]

    def _np_values(self):
        """Plain values of the place, the same keys for the order and the window."""
        self.ensure_one()
        return {
            "packaging_kind": self.np_packaging_kind or "own",
            "package": self.np_package_type_id,
            "dims_cm": self._np_dims_cm(),
            "goods_weight": self.np_goods_weight,
            "box_weight": self.np_box_weight,
            "weight": self.np_weight,
            "is_manual": self.np_is_manual,
            "contents": self._np_contents(),
        }

    @api.onchange("np_package_type_id")
    def _onchange_np_package_type_id(self):
        """A chosen box gives its size, its weight and its packaging kind; the weight of the place is
        goods + box (still editable)."""
        package = self.np_package_type_id
        if not package:
            return
        self.np_packaging_kind = "np" if package.package_carrier_type == "novaposhta" else "own"
        self.np_length_cm, self.np_width_cm, self.np_height_cm = [
            np_utils.odoo_length_to_cm(self.env, package[f]) for f in ("packaging_length", "width", "height")]
        self.np_box_weight = package.base_weight
        self.np_weight = round(self.np_goods_weight + package.base_weight, 3)

    @api.onchange("np_packaging_kind")
    def _onchange_np_packaging_kind(self):
        package = self.np_package_type_id
        if package and ("np" if package.package_carrier_type == "novaposhta" else "own") != self.np_packaging_kind:
            self.np_package_type_id = False


class SaleOrderNpSeat(models.Model):
    """A place of the waybill of the order. Only an order with two places or more has these records;
    one place lives in the Nova Poshta fields of the order itself (see sale.order._np_seat_rows)."""
    _name = "sale.order.np.seat"
    _inherit = ["np.seat.mixin"]
    _description = "Nova Poshta place of a sales order"

    order_id = fields.Many2one("sale.order", required=True, ondelete="cascade", index=True)
    line_ids = fields.One2many("sale.order.np.seat.line", "seat_id", string="Goods", copy=True)

    def _np_contents(self):
        self.ensure_one()
        contents = {}
        for line in self.line_ids:
            contents[line.product_id] = contents.get(line.product_id, 0.0) + line.qty
        return contents

    @api.depends("line_ids.product_id", "line_ids.qty", "np_is_manual")
    def _compute_np_contents_text(self):
        return super()._compute_np_contents_text()


class SaleOrderNpSeatLine(models.Model):
    _name = "sale.order.np.seat.line"
    _description = "Goods of a Nova Poshta place"

    seat_id = fields.Many2one("sale.order.np.seat", required=True, ondelete="cascade", index=True)
    product_id = fields.Many2one("product.product", required=True, ondelete="cascade")
    qty = fields.Float(string="Quantity", digits="Product Unit")


class ChooseDeliveryCarrierNpSeat(models.TransientModel):
    """A place in the "Add shipping method" window (copied to sale.order.np.seat on 'Add')."""
    _name = "choose.delivery.carrier.np.seat"
    _inherit = ["np.seat.mixin"]
    _description = "Nova Poshta place in the shipping window"

    wizard_id = fields.Many2one("choose.delivery.carrier", required=True, ondelete="cascade")
    # {product id: qty}: filled by the program only, never edited
    np_contents = fields.Json(string="Goods")
    np_number = fields.Integer(string="No.", compute="_compute_np_number")
    # The column 'What is inside' of the window: the goods and, on a second line, the weight split
    # into goods + box (a place added by hand has no goods: only its text).
    np_contents_detail = fields.Text(string="What is inside, with the weight", compute="_compute_np_contents_detail")

    def _np_contents(self):
        self.ensure_one()
        Product = self.env["product.product"]
        return {Product.browse(int(key)): qty for key, qty in (self.np_contents or {}).items()}

    @api.depends("np_contents", "np_is_manual")
    def _compute_np_contents_text(self):
        return super()._compute_np_contents_text()

    @api.depends("np_contents", "np_is_manual", "np_goods_weight", "np_box_weight")
    def _compute_np_contents_detail(self):
        uom = self.env["product.template"]._get_weight_uom_name_from_ir_config_parameter()
        for seat in self:
            text = seat.np_contents_text or ""
            if not seat.np_is_manual:
                text += "\n" + _("weight: goods %(goods)s + box %(box)s %(uom)s",
                                 goods=np_utils.format_number(self.env, seat.np_goods_weight, 2),
                                 box=np_utils.format_number(self.env, seat.np_box_weight, 2), uom=uom)
            seat.np_contents_detail = text.strip() or False

    @api.depends("wizard_id.np_seat_ids", "sequence")
    def _compute_np_number(self):
        for seat in self:
            rows = list(seat.wizard_id.np_seat_ids)
            seat.np_number = rows.index(seat) + 1 if seat in rows else 0
