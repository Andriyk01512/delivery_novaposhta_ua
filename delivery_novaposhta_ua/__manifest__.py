{
    "name": "Nova Poshta Shipping (Ukraine)",
    "summary": "Nova Poshta (Ukraine) as a delivery method: rates in the order, waybill (TTN) on delivery "
               "validation, label, tracking, cash on delivery.",
    "description": """
Nova Poshta delivery method for Odoo 19 Community. Not affiliated with Nova Poshta.

* two connection modes: test (third-party emulator, its address is set in the delivery method) and production API
* delivery to a branch, a parcel locker or an address; search of cities, branches and streets with a local cache
* cargo types: parcels, documents, tires and wheels, pallets; several places; Odoo package types
* price in the sales order, cash on delivery, return of documents, payers of the delivery
* waybill (TTN) when the delivery order is validated; change and cancel it; print the label
* scheduled status update, expected delivery date, customer address book of recipients
* partial shipments: cash on delivery and the return of documents go with the first waybill
* Ukrainian translation
    """,
    "version": "19.0.1.61.0",
    "category": "Inventory/Delivery",
    "author": "Andrii Servetnyk",
    "website": "https://github.com/Andriyk01512/delivery_novaposhta_ua",
    "license": "LGPL-3",
    "depends": ["stock_delivery"],
    "data": [
        "security/ir.model.access.csv",
        "security/ir_rules.xml",
        "data/np_status_map_data.xml",
        "data/ir_cron_data.xml",
        "data/mail_activity_type_data.xml",
        "views/np_status_map_views.xml",
        "views/np_warehouse_type_views.xml",
        "views/delivery_carrier_views.xml",
        "views/res_partner_views.xml",
        "views/sale_order_views.xml",
        "views/choose_delivery_carrier_views.xml",
        "views/stock_picking_views.xml",
        "views/product_template_views.xml",
        "views/product_category_views.xml",
        "report/np_waybill_report.xml",
    ],
    "assets": {
        "web.assets_backend": [
            # shows 0 as an empty field: the sizes of a place not measured yet (documents, pallets)
            "delivery_novaposhta_ua/static/src/np_float_blank.js",
            # hides the header of the empty list of places (one place) in the shipping window
            "delivery_novaposhta_ua/static/src/np_seat_list.css",
        ],
    },
    "installable": True,
    "application": False,
    "auto_install": False,
}
