from odoo import api, fields, models, _

from . import np_utils

NP_CARRIER_TYPE = "novaposhta"


class StockPackageType(models.Model):
    _inherit = "stock.package.type"

    package_carrier_type = fields.Selection(
        selection_add=[(NP_CARRIER_TYPE, "Nova Poshta")],
        ondelete={NP_CARRIER_TYPE: "set default"},
    )
    # "Nova Poshta package" flag = package_carrier_type == 'novaposhta' (standard field of stock_delivery).
    np_pack_ref = fields.Char(string="Nova Poshta package Ref", copy=False, index=True)
    np_prod_environment = fields.Boolean(
        string="Production data", default=False,
        help="Nova Poshta packages of the test emulator and of the production API have different Refs.")
    # Nova Poshta's directory also holds bags, envelopes, sacks, pallets (TypeOfPacking is not used by the
    # API), so its packages are not chosen automatically until the owner marks them.
    np_autopack = fields.Boolean(
        string="Auto-selection", default=True,
        help="Only marked boxes are used for the automatic choice; any box can be chosen by hand in the window.")

    _np_pack_ref_uniq = models.Constraint(
        "unique(np_pack_ref, np_prod_environment)",
        "This Nova Poshta package is already loaded.",
    )

    @api.depends("package_carrier_type")
    def _compute_length_uom_name(self):
        # stock_delivery blanks the unit for carrier types; for NP we convert, so show it.
        np_packages = self.filtered(lambda p: p.package_carrier_type == NP_CARRIER_TYPE)
        for package in np_packages:
            package.length_uom_name = np_utils.length_uom_name(self.env)
        super(StockPackageType, self - np_packages)._compute_length_uom_name()

    @api.depends("package_carrier_type")
    @api.depends_context("np_box_label")
    def _compute_display_name(self):
        super()._compute_display_name()
        if self.env.context.get("np_box_label"):
            # Own boxes and Nova Poshta boxes in one list (default box of a product): tell them apart.
            for package in self.filtered(lambda p: p.package_carrier_type == NP_CARRIER_TYPE):
                package.display_name = "%s · %s" % (package.display_name, _("Nova Poshta"))
