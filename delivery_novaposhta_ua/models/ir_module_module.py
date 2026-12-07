from odoo import models

from .np_package_type import NP_CARRIER_TYPE


class IrModuleModule(models.Model):
    _inherit = "ir.module.module"

    def action_view_delivery_methods(self):
        """'Delivery methods' of the module card (Apps → delivery providers). Odoo takes the provider from the
        module name ('delivery_novaposhta_ua' → 'novaposhta_ua'), which is not a delivery type: the search
        default of an unknown value breaks the list in the browser. Our type is 'novaposhta'."""
        action = super().action_view_delivery_methods()
        if action and self.name == "delivery_novaposhta_ua":
            action["context"] = {"search_default_delivery_type": NP_CARRIER_TYPE,
                                 "default_delivery_type": NP_CARRIER_TYPE}
        return action
