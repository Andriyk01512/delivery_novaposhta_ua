from odoo import fields, models


class NpCounterparty(models.Model):
    """Cache of sender counterparties received from Nova Poshta."""
    _name = "np.counterparty"
    _description = "Nova Poshta counterparty"
    _order = "name"

    name = fields.Char(required=True)
    ref = fields.Char(string="Nova Poshta Ref", required=True, index=True)
    carrier_id = fields.Many2one("delivery.carrier", required=True, ondelete="cascade", index=True)
    contact_ids = fields.One2many("np.contact.person", "counterparty_id", string="Contact persons")

    _ref_carrier_uniq = models.Constraint(
        "unique(carrier_id, ref)", "This counterparty is already stored for the delivery method.")


class NpContactPerson(models.Model):
    """Cache of contact persons of a counterparty."""
    _name = "np.contact.person"
    _description = "Nova Poshta contact person"
    _order = "name"

    name = fields.Char(required=True)
    ref = fields.Char(string="Nova Poshta Ref", required=True, index=True)
    counterparty_id = fields.Many2one("np.counterparty", required=True, ondelete="cascade", index=True)
    carrier_id = fields.Many2one(related="counterparty_id.carrier_id", store=True, index=True)

    _ref_counterparty_uniq = models.Constraint(
        "unique(counterparty_id, ref)", "This contact person is already stored.")
