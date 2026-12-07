# Nova Poshta Shipping (Ukraine) — `delivery_novaposhta_ua`

Nova Poshta as a delivery method of **Odoo 19 Community**: price in the sales order, waybill (TTN) when the
delivery order is validated, label, tracking, cash on delivery.

- License: **LGPL-3** (files `LICENSE` and `COPYING`). Copyright (C) 2026 Andrii Servetnyk.
- Version: see `__manifest__.py`.
- **Not affiliated with Nova Poshta.** "Nova Poshta" is a trademark of its owner; this module only uses its
  public API.
- Nova Poshta name and logo are trademarks of their respective owners and are used here only to identify the
  integration; this project is not affiliated with Nova Poshta.

> **The test mode uses a third-party emulator, not Nova Poshta.** Its address is set in the delivery method
> (default `https://novaposhta.dzyga.ua`). Use only its test key and invented recipients there, never real
> customer data. The production mode talks to the Nova Poshta API directly.

## Features

- Delivery method **Nova Poshta** with two connection modes: **Test (emulator)** and **Production**.
- *Add shipping* window of the sales order: recipient (private person or organization), delivery to a branch,
  a parcel locker or an address; search of cities, branches and streets with a local cache.
- Cargo types as in the Nova Poshta account: parcels and cargo, documents, tires and wheels, pallets; several
  places; Odoo package types and Nova Poshta packages.
- Price from the Nova Poshta API; payers of the delivery, cash on delivery, return of documents.
- Waybill when the delivery order is validated (standard Odoo mechanism); change the waybill until the label is
  printed; cancel it; print the label (A4, Zebra).
- Scheduled status update, expected delivery date, notes in the chatter.
- Customer address book: saved recipients and addresses of the delivery address.
- Ukrainian translation (`i18n/uk.po`). Without the Ukrainian language the interface is English.

Depends only on standard modules (`stock_delivery` and what it pulls in). No extra Python packages (the optional
`python-stdnum`, shipped with Odoo, checks the ЄДРПОУ code), no demo data, no preloaded Nova Poshta data:
cities, branches and the sender come from the Nova Poshta API or are typed by the user.

## Install

1. Copy the folder `delivery_novaposhta_ua` into an addons directory of your Odoo 19 server.
2. Restart Odoo. Developer mode → Apps → **Update Apps List**.
3. Find **Nova Poshta Shipping (Ukraine)** → **Install**.

Command line: `odoo -d <db> -i delivery_novaposhta_ua --stop-after-init`.
Upgrade: `odoo -d <db> -u delivery_novaposhta_ua --stop-after-init`, then restart the Odoo service.

Tests (they never call Nova Poshta, the API is mocked):
`odoo -d <test db> -i delivery_novaposhta_ua --test-enable --test-tags /delivery_novaposhta_ua --stop-after-init`.

## Get a Nova Poshta API key

1. Log in to the Nova Poshta business account (`my.novaposhta.ua`).
2. Settings → Security → API keys → create a key (menu names may change on the Nova Poshta side).
3. The test mode needs the key of the **emulator** (ask its owner); the production key is for the
   *Production* mode only.

Keys are typed **only** in the delivery method form (visible to administrators only), never in files. The key
is part of the label URL (a Nova Poshta design): the module hides it in its logs.

## Set up

1. Inventory → Configuration → Delivery → **Delivery Methods** → New → Provider **Nova Poshta**.
2. Tab **Nova Poshta settings** (administrators only):
   - **Environment**: off = emulator, on = production. Enter the key of the chosen mode. In the test mode
     **Emulator address** can be changed (https://host only).
   - **Test connection**.
   - **Sender**: counterparty and contact person (*Refresh from NP*), phone `+380XXXXXXXXX`, city and branch
     or parcel locker. One sending point per delivery method.
   - Defaults: cargo type, payers, payment form, label format, minimum weight, package; *Load Nova Poshta
     packages*; option **Show hints**.
3. The delivery method belongs to a company (through its delivery product): each company has its own method,
   key and sender.
4. The **operation type** of the delivery must have **Generate Shipping Labels** on (default for outgoing
   types), otherwise the transfer is validated without a waybill; *Send to Shipper* creates it later.
5. Prices of Nova Poshta are in UAH: if the order currency is not UAH, the database needs an active UAH currency
   with a rate (the window warns otherwise).

## Known limitations

- **Partial shipments (backorders).** Cash on delivery (the whole amount) and the return of documents go only
  with the first waybill of the order; the other waybills are made without them (a yellow hint says so). If the
  first waybill is cancelled, the next new one gets them again. **The places, the weight and the declared value
  of every waybill are those of the whole order.**
- Cash on delivery is the goods of the order; with the delivery payer *Sender* the delivery line stays in the
  invoice (the customer pays the delivery separately).
- 24 status codes of Nova Poshta are preloaded with a meaning; another code is added in
  *Nova Poshta status codes* (a log warning names an unknown code).
- Sending from a parcel locker: the order price is calculated as from a branch; Nova Poshta deletes the waybill
  if the parcel is not handed in within 6 hours.
- Changing a waybill is possible until the label is printed or the parcel is handed over; some changes
  (another city of the sender, private person ↔ organization) are not checked on the production API.
- A recipient counterparty is created in Nova Poshta before every waybill: duplicates may appear in the
  Nova Poshta account.
- Volumetric weight is not calculated by the module (weight and sizes are sent to Nova Poshta).
- Cancelling a waybill after the label is printed may be refused by Nova Poshta.

## Support

Questions and bug reports: **GitHub Issues** of this repository. Please never post API keys or real customer
data there.

---

## Українською

Модуль «Нова пошта» як спосіб доставки Odoo 19 Community: вартість у замовленні, ТТН при підтвердженні
відвантаження, етикетка, відстеження, накладений платіж, повернення документів. Ліцензія LGPL-3.
**Не пов'язаний з компанією «Нова пошта».** Тестовий режим працює через сторонній емулятор (адреса задається
у способі доставки): лише тестовий ключ і вигадані одержувачі. Часткове відвантаження: накладений платіж і
повернення документів — тільки в першій ТТН замовлення; місця, вага й оголошена вартість кожної ТТН — усього
замовлення. Питання та помилки — GitHub Issues.
