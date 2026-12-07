from odoo import _, fields, models
from odoo.exceptions import UserError

from . import np_utils


class NpSenderWizard(models.TransientModel):
    """Asks for the name and phone and creates the sender counterparty in Nova Poshta."""
    _name = "np.sender.wizard"
    _description = "Create Nova Poshta sender"

    carrier_id = fields.Many2one("delivery.carrier", required=True, ondelete="cascade")
    last_name = fields.Char(string="Last name", required=True)
    first_name = fields.Char(string="First name", required=True)
    phone = fields.Char(string="Phone", required=True, help="Format +380XXXXXXXXX")

    def action_create(self):
        self.ensure_one()
        carrier = self.carrier_id
        if carrier.np_sender_ref and not self.env.context.get("np_force_new_sender"):
            raise UserError(_("A sender is already set. Confirm creating another one explicitly."))
        phone = np_utils.phone_for_api(self.phone)
        data = self.env["np.api.client"].call(carrier, "Counterparty", "save", {
            "FirstName": self.first_name.strip(),
            "LastName": self.last_name.strip(),
            "Phone": phone,
            "CounterpartyType": "PrivatePerson",
            "CounterpartyProperty": "Sender",
        })
        if not data or not data[0].get("Ref"):
            raise UserError(_("Nova Poshta did not return the created sender."))
        item = data[0]
        contacts = (item.get("ContactPerson") or {}).get("data") or []
        if not contacts or not contacts[0].get("Ref"):
            raise UserError(_("Nova Poshta did not return a contact person for the sender."))
        full_name = "%s %s" % (self.last_name.strip(), self.first_name.strip())
        counterparty = carrier._np_store_counterparty(item["Ref"], full_name)
        contact = carrier._np_store_contact(counterparty, contacts[0]["Ref"], full_name)
        carrier.write({
            "np_sender_counterparty_id": counterparty.id,
            "np_sender_contact_id": contact.id,
            "np_sender_ref": counterparty.ref,
            "np_sender_contact_ref": contact.ref,
            "np_sender_phone": np_utils.normalize_phone(self.phone),
        })
        return {"type": "ir.actions.act_window_close"}
