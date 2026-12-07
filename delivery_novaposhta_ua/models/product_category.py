from odoo import _, api, fields, models

from . import np_constants as const

TIRES = "TiresWheels"


class ProductCategory(models.Model):
    _name = "product.category"
    _inherit = ["product.category", "np.hints.mixin"]

    np_description = fields.Char(
        string="Description for NP",
        help="How the products of this category are named in the description of the Nova Poshta waybill. "
             "Empty: taken from the parent category.")
    np_cargo_type = fields.Selection(
        const.CARGO_TYPES, string="NP cargo type",
        help="All the products of this category (and of its subcategories) go as this cargo type by default. "
             "A product may set its own type. Empty: the type of the parent category, else of the delivery method.")
    # Only the kinds of the production directory: the window of a test delivery method finds the same kind by
    # its Ref (decision of the owner, 03.12.2026).
    np_tires_wheels_id = fields.Many2one(
        "np.tires.wheels", string="Tires/wheels kind", domain=[("prod_environment", "=", True)],
        ondelete="set null", index="btree_not_null",
        help="Shown only for the type 'Tires and wheels'. The kind by default for all the products of the "
             "category; a product may set another one.")
    # What the empty fields mean now (dynamic placeholders of the form, not stored).
    np_cargo_type_effective = fields.Selection(
        const.CARGO_TYPES, string="NP cargo type (in effect)", compute="_compute_np_cargo_hints")
    np_cargo_type_placeholder = fields.Char(string="Cargo type placeholder", compute="_compute_np_cargo_hints")
    np_tires_placeholder = fields.Char(string="Tires/wheels kind placeholder", compute="_compute_np_cargo_hints")

    def _np_description_source(self):
        """(text, category) of the nearest category up the parents (this one first) with the field
        filled; ("", empty) when none has it. Odoo forbids loops in the category tree."""
        self.ensure_one()
        categ = self
        while categ:
            text = (categ.np_description or "").strip()
            if text:
                return text, categ
            categ = categ.parent_id
        return "", self.browse()

    def _np_cargo_type_source(self):
        """(code, category) of the nearest category up the parents (this one first) with a cargo type;
        (False, empty) when none has it: the delivery method decides."""
        self.ensure_one()
        categ = self
        while categ:
            if categ.np_cargo_type:
                return categ.np_cargo_type, categ
            categ = categ.parent_id
        return False, self.browse()

    def _np_tires_kind_source(self):
        """(kind, category) of the nearest category up the parents (this one first) that goes as 'Tires and
        wheels' and has a kind; (empty, empty) when none. The kind of a category of another type is a hidden
        old value and is never used."""
        self.ensure_one()
        categ = self
        while categ:
            if categ.np_tires_wheels_id and categ._np_cargo_type_source()[0] == TIRES:
                return categ.np_tires_wheels_id, categ
            categ = categ.parent_id
        return self.env["np.tires.wheels"], self.browse()

    @api.depends("np_cargo_type", "np_tires_wheels_id", "parent_id")
    @api.depends_context("lang")
    def _compute_np_cargo_hints(self):
        labels = dict(self._fields["np_cargo_type"]._description_selection(self.env))
        for categ in self:
            code = categ._np_cargo_type_source()[0]
            categ.np_cargo_type_effective = code
            parent_code = categ.parent_id._np_cargo_type_source()[0] if categ.parent_id else False
            categ.np_cargo_type_placeholder = (
                _("As in the parent category: %s", labels[parent_code]) if parent_code
                else _("As in the delivery method"))
            kind = categ.parent_id._np_tires_kind_source()[0] if categ.parent_id else False
            categ.np_tires_placeholder = self._np_tires_placeholder(
                kind and _("As in the parent category: %s", kind.display_name))

    @api.model
    def _np_tires_placeholder(self, inherited):
        """Placeholder of an empty kind: load the directory first, else the inherited kind (text), else
        'choose'."""
        if self._np_tires_directory_is_empty():
            return _("Load the directories (delivery method, 'Load tires and wheels')")
        return inherited or _("Choose the kind")

    @api.model
    def _np_tires_directory_is_empty(self):
        """No kind of the production directory is loaded yet (the field offers only those)."""
        return not self.env["np.tires.wheels"].sudo().search_count([("prod_environment", "=", True)], limit=1)
