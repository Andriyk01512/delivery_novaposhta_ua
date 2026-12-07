from odoo import _, api, fields, models
from odoo.exceptions import ValidationError

from . import np_constants as const

TIRES = "TiresWheels"


class ProductTemplate(models.Model):
    _name = "product.template"
    _inherit = ["product.template", "np.hints.mixin"]

    np_default_package_id = fields.Many2one(
        "stock.package.type", string="Default box",
        domain="[('package_carrier_type', 'in', ('none', 'novaposhta', False))]", index="btree_not_null",
        ondelete="set null",
        help="The box this product is usually packed in. The box suggested in the \"Add shipping method\" "
             "window is not smaller than it; if all the goods of the order fit it, this box is taken.")
    np_pack_separately = fields.Boolean(
        string="Pack separately",
        help="This product is not put in one box with other products (several items of it may share a box).")
    np_description = fields.Char(
        string="Description for NP",
        help="How this product is named in the description of the Nova Poshta waybill. "
             "Empty: the field of the category (or of its parents), else the name of the product.")
    # What the waybill gets for this product now and where it comes from (read only, not stored).
    np_description_preview = fields.Char(string="Goes to the waybill", compute="_compute_np_description_preview")
    np_cargo_type = fields.Selection(
        const.CARGO_TYPES, string="NP cargo type",
        help="The cargo type of the waybill for this product. Empty: the type of the category (or of its "
             "parents), else of the delivery method. The window of the delivery decides by all the goods of "
             "the order; the type can always be changed there by hand.")
    # Only the kinds of the production directory (see product.category.np_tires_wheels_id).
    np_tires_wheels_id = fields.Many2one(
        "np.tires.wheels", string="Tires/wheels kind", domain=[("prod_environment", "=", True)],
        ondelete="set null", index="btree_not_null",
        help="Shown only for the type 'Tires and wheels'. Optional when the category has a kind; the kind of "
             "the product wins. The window of the delivery puts it into the table of kinds, the quantity is "
             "the quantity of the order line.")
    # What the empty fields mean now and what the waybill gets (read only, not stored).
    np_cargo_type_effective = fields.Selection(
        const.CARGO_TYPES, string="NP cargo type (in effect)", compute="_compute_np_cargo_hints")
    np_cargo_type_placeholder = fields.Char(string="Cargo type placeholder", compute="_compute_np_cargo_hints")
    np_tires_placeholder = fields.Char(string="Tires/wheels kind placeholder", compute="_compute_np_cargo_hints")
    np_cargo_preview = fields.Char(string="Cargo type in the waybill", compute="_compute_np_cargo_hints")
    # the problem of the blue line, shown in yellow when the hints are off
    np_tires_kind_warning = fields.Char(string="Kind of tires is not set", compute="_compute_np_cargo_hints")

    # Size of one product unit in centimeters, whatever the length unit of the database is (mm / ft is
    # only for packages). Empty / 0 = unknown. Used for the "may not fit the box" hint only; it never
    # goes to Nova Poshta. The standard volume is not used.
    np_item_length_cm = fields.Float(string="Product length, cm", digits=(16, 2))
    np_item_width_cm = fields.Float(string="Product width, cm", digits=(16, 2))
    np_item_height_cm = fields.Float(string="Product height, cm", digits=(16, 2))
    np_item_volume_m3 = fields.Float(
        string="Length x width x height, m³", digits=(16, 6), compute="_compute_np_item_volume_m3")

    @api.depends("np_item_length_cm", "np_item_width_cm", "np_item_height_cm")
    def _compute_np_item_volume_m3(self):
        for product in self:
            product.np_item_volume_m3 = round(
                product.np_item_length_cm * product.np_item_width_cm * product.np_item_height_cm / 1_000_000, 6)

    @api.constrains("np_item_length_cm", "np_item_width_cm", "np_item_height_cm")
    def _check_np_item_dims(self):
        for product in self:
            if min(product.np_item_length_cm, product.np_item_width_cm, product.np_item_height_cm) < 0:
                raise ValidationError(_("Product dimensions cannot be negative."))

    def _np_description_source(self):
        """(text, source) of this product in the description of the waybill: its own field
        (source "product"), else the nearest category up the parents with the field filled (that
        category), else the name of the product (source "name")."""
        self.ensure_one()
        own = (self.np_description or "").strip()
        if own:
            return own, "product"
        text, categ = self.categ_id._np_description_source() if self.categ_id else ("", None)
        if text:
            return text, categ
        return (self.name or "").strip(), "name"

    def _np_description_name(self):
        """The name of this product in the description of the waybill."""
        self.ensure_one()
        return self._np_description_source()[0]

    @api.depends("np_description", "name", "categ_id")
    @api.depends_context("lang")
    def _compute_np_description_preview(self):
        for product in self:
            text, source = product._np_description_source()
            # `source` is the text "product" / "name" or a category record: a record is never compared with
            # a text (Odoo 19 warns about such a comparison)
            if not text:
                product.np_description_preview = False
            elif not isinstance(source, str):
                product.np_description_preview = _("Goes to the waybill now: %(text)s (from the category "
                                                   "'%(category)s')", text=text, category=source.complete_name)
            elif source == "product":
                product.np_description_preview = _("Goes to the waybill now: %(text)s (own description of the "
                                                   "product)", text=text)
            else:
                product.np_description_preview = _("Goes to the waybill now: %(text)s (from the name of the "
                                                   "product)", text=text)

    def _np_cargo_type_source(self):
        """(code, source) of the cargo type of this product: its own field (source "product"), else the
        nearest category up the parents with a type (that category), else (False, "carrier"): the delivery
        method decides."""
        self.ensure_one()
        if self.np_cargo_type:
            return self.np_cargo_type, "product"
        code, categ = self.categ_id._np_cargo_type_source() if self.categ_id else (False, None)
        if code:
            return code, categ
        return False, "carrier"

    def _np_tires_kind_source(self):
        """(kind, source) of tires and wheels of this product: its own kind (source "product"), else the
        nearest category up the parents that goes as 'Tires and wheels' and has a kind (that category), else
        (empty, None). Only for a product that goes as 'Tires and wheels' (else (empty, None)): a kind left on
        another type is hidden and never used."""
        self.ensure_one()
        kinds = self.env["np.tires.wheels"]
        if self._np_cargo_type_source()[0] != TIRES:
            return kinds, None
        if self.np_tires_wheels_id:
            return self.np_tires_wheels_id, "product"
        kind, categ = self.categ_id._np_tires_kind_source() if self.categ_id else (kinds, None)
        return (kind, categ) if kind else (kinds, None)

    @api.depends("np_cargo_type", "np_tires_wheels_id", "categ_id")
    @api.depends_context("lang")
    def _compute_np_cargo_hints(self):
        Category = self.env["product.category"]
        labels = dict(self._fields["np_cargo_type"]._description_selection(self.env))
        for product in self:
            code, source = product._np_cargo_type_source()
            product.np_cargo_type_effective = code
            categ_code = product.categ_id._np_cargo_type_source()[0] if product.categ_id else False
            product.np_cargo_type_placeholder = (
                _("As in the category: %s", labels[categ_code]) if categ_code
                else _("As in the delivery method"))
            categ_kind = (product.categ_id._np_tires_kind_source()[0]
                          if product.categ_id and code == TIRES else False)
            product.np_tires_placeholder = Category._np_tires_placeholder(
                categ_kind and _("As in the category: %s", categ_kind.display_name))
            product.np_cargo_preview = product._np_cargo_preview_text(code, source, labels)
            product.np_tires_kind_warning = (
                product._np_tires_kind_missing_text()
                if code == TIRES and not product._np_tires_kind_source()[0] else False)

    @api.model
    def _np_tires_kind_missing_text(self):
        return _("The kind of tires/wheels is not set on the product or its category: choose it in the "
                 "shipping window.")

    def _np_cargo_preview_text(self, code, source, labels):
        """Blue line of the product form: the cargo type of the waybill and where it comes from; for tires
        and wheels also the kind that goes to the table of kinds."""
        self.ensure_one()
        if not code:
            return _("Cargo type in the waybill: as in the delivery method.")
        if source == "product":
            text = _("Cargo type in the waybill: %(type)s (set on the product).", type=labels[code])
        else:
            text = _("Cargo type in the waybill: %(type)s (from the category '%(category)s').",
                     type=labels[code], category=source.name)
        if code != TIRES:
            return text
        kind, kind_source = self._np_tires_kind_source()
        if not kind:
            return "%s %s" % (text, self._np_tires_kind_missing_text())
        where = (_("kind of the product") if kind_source == "product"
                 else _("kind of the category '%s'", kind_source.name))
        return "%s %s" % (text, _(
            "The table of kinds gets: %(kind)s × the quantity of the order line (%(where)s).",
            kind=kind.display_name, where=where))

    def _np_item_dims_cm(self):
        """(length, width, height) in cm, or None unless all three are filled (greater than zero)."""
        self.ensure_one()
        dims = (self.np_item_length_cm, self.np_item_width_cm, self.np_item_height_cm)
        return dims if all(d > 0 for d in dims) else None
