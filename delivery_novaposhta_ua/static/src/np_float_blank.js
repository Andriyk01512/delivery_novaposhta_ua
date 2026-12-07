/** @odoo-module **/
// A float field that shows 0 as an empty field (the standard one shows "0,0": the server never sends an empty
// float). Used for the sizes of a place that is not measured yet: documents sent from a parcel locker and the
// places of pallets. Only the display changes: the value stays 0 and typing works as in the standard field.
import { registry } from "@web/core/registry";
import { FloatField, floatField } from "@web/views/fields/float/float_field";

export class NpFloatBlankField extends FloatField {
    get formattedValue() {
        return this.value === 0 ? "" : super.formattedValue;
    }
}

registry.category("fields").add("np_float_blank", { ...floatField, component: NpFloatBlankField });
