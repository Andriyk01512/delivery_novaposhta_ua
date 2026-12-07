"""The Ukrainian translation really reaches the views: uk.po is loaded into a fresh language and the
window is read in Ukrainian. make i18n-check only compares files; this catches view terms that the
loaded translation does not cover (a changed msgid, whitespace inside a term, a missed .pot update)."""
from lxml import etree

from odoo.tests import TransactionCase, tagged

MODULE = "delivery_novaposhta_ua"


@tagged("post_install", "-at_install")
class TestNpUkrainianViews(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env["res.lang"]._activate_lang("uk_UA")
        cls.env["ir.module.module"]._load_module_terms([MODULE], ["uk_UA"], overwrite=True)

    def _texts(self, model, xmlid, xpath="//div[@name='np_block']"):
        arch = self.env[model].with_context(lang="uk_UA").get_view(self.env.ref(xmlid).id)["arch"]
        root = etree.fromstring(arch)
        block = root.xpath(xpath)[0]
        strings = {node.get("string") for node in block.iter() if node.get("string")}
        texts = {" ".join(t.split()) for t in block.itertext() if t.strip()}
        return strings | texts

    def test_shipping_window_in_ukrainian(self):
        texts = self._texts("choose.delivery.carrier", "delivery.choose_delivery_carrier_view_form")
        for uk in ("Звідки", "Куди", "Одержувач", "Відправлення", "Оплата", "Вартість", "Тип відправлення",
                   "Тип доставки", "Відділення", "Поштомат", "Місто", "Отримати ставку",
                   "Зі збережених точок"):
            self.assertIn(uk, texts)
        for en in ("From", "To", "Payment", "Send type", "Branch", "Parcel locker", "Get rate", "Cost",
                   "Recipient", "Shipment", "Delivery type", "City", "From saved points"):
            self.assertNotIn(en, texts)

    def test_print_menu_item_in_ukrainian(self):
        report = self.env.ref("delivery_novaposhta_ua.action_report_np_waybill").with_context(lang="uk_UA")
        self.assertEqual(report.name, "Друкувати ТТН Нова Пошта")

    def test_order_tab_in_ukrainian(self):
        texts = self._texts("sale.order", "sale.view_order_form", "//page[@name='novaposhta']")
        for uk in ("Звідки", "Куди", "Одержувач", "Відправлення", "Оплата", "Вартість", "ТТН", "Номер ТТН",
                   "Статус", "Передача", "Тип доставки", "Місто", "Відділення", "Поштомат", "Прізвище",
                   "Ім'я", "По батькові", "Телефон", "Розміри, см", "Вага", "Доставка"):
            self.assertIn(uk, texts)
        for en in ("From", "To", "Waybill", "Waybill number", "Status", "Delivery transfer", "Delivery type",
                   "City", "Last name", "Phone", "Weight", "Delivery", "Cost"):
            self.assertNotIn(en, texts)

    def _selection_labels(self, model, names):
        """{field: {value: Ukrainian label}} as the client gets them (fields_get in Ukrainian)."""
        fields = self.env[model].with_context(lang="uk_UA").fields_get(names, ["selection"])
        return {name: dict(fields[name]["selection"]) for name in names}

    def _assert_selections_translated(self, model, names):
        fields = self.env[model].with_context(lang="en_US").fields_get(names, ["selection"])
        english = {name: dict(fields[name]["selection"]) for name in names}
        ukrainian = self._selection_labels(model, names)
        same = {"0.1 kg", "0.5 kg", "1 kg"}     # numbers that read the same in both languages
        for name in names:
            for value, label in english[name].items():
                if label in same:
                    continue
                self.assertNotEqual(ukrainian[name][value], label, "%s.%s = %s" % (model, name, value))

    def test_order_tab_choices_in_ukrainian(self):
        labels = self._selection_labels("sale.order", ["np_sender_point_kind"])["np_sender_point_kind"]
        self.assertEqual((labels["branch"], labels["postomat"]), ("Відділення", "Поштомат"))
        self._assert_selections_translated("sale.order", [
            "np_sender_point_kind", "np_delivery_kind", "np_cargo_type", "np_packaging_kind",
            "np_payer_type", "np_backward_payer_type", "np_state", "np_cod_state"])

    def test_window_choices_in_ukrainian(self):
        labels = self._selection_labels("choose.delivery.carrier", ["np_sender_kind"])["np_sender_kind"]
        self.assertEqual((labels["branch"], labels["postomat"]), ("Відділення", "Поштомат"))
        self._assert_selections_translated("choose.delivery.carrier", [
            "np_sender_kind", "np_delivery_kind", "np_cargo_type", "np_packaging_kind", "np_payer_type",
            "np_backward_payer_type", "np_doc_payment_method", "np_documents_weight"])

    def test_cargo_types_and_hints_in_ukrainian(self):
        """Four items as in the account of Nova Poshta."""
        labels = self._selection_labels("choose.delivery.carrier", ["np_cargo_type"])["np_cargo_type"]
        self.assertEqual(labels, {"Parcel": "Посилки та вантажі", "Documents": "Документи",
                                  "TiresWheels": "Шини та диски", "Pallet": "Палети"})
        texts = self._texts("choose.delivery.carrier", "delivery.choose_delivery_carrier_view_form")
        for uk in ("Розмір місця", "Підставлено за типом вантажу", "Документи: одне місце, вага 0,1 / 0,5 / 1 кг.",
                   "(за довідником НП)", "Шини та диски", "+ Додати вид"):
            self.assertIn(uk, texts)

    def test_product_block_in_ukrainian(self):
        arch = self.env["product.template"].with_context(lang="uk_UA").get_view(
            self.env.ref("product.product_template_form_view").id)["arch"]
        root = etree.fromstring(arch)
        texts = set()
        for xpath in ("//group[@name='np_product']", "//div[@name='np_product_hints']"):
            block = root.xpath(xpath)[0]
            texts |= {node.get("string") for node in block.iter() if node.get("string")}
            texts |= {" ".join(t.split()) for t in block.itertext() if t.strip()}
        for uk in ("Нова пошта", "Розміри товару", "см", "м³",
                   "Цей товар не кладеться в одну коробку з іншими товарами.",
                   "Вага товару 0 (блок «Логістика»). Вкажіть вагу: вона потрібна для розрахунку і ТТН."):
            self.assertIn(uk, texts)
        for en in ("Nova Poshta", "Product dimensions", "cm", "m³"):
            self.assertNotIn(en, texts)
        product = self.env["product.template"].create({"name": "Чашка", "np_description": "Кружка"})
        self.assertEqual(product.with_context(lang="uk_UA").np_description_preview,
                         "Зараз у ТТН піде: «Кружка» (власний опис товару)")

    def test_cargo_type_of_product_and_category_in_ukrainian(self):
        """19.0.1.54.0: the cargo type and the kind of tires on the product and the category (mockups 41-43)."""
        texts = set()
        for model, xmlid in (("product.template", "product.product_template_form_view"),
                             ("product.category", "product.product_category_form_view")):
            root = etree.fromstring(self.env[model].with_context(lang="uk_UA").get_view(
                self.env.ref(xmlid).id)["arch"])
            texts |= {" ".join(t.split()) for t in root.itertext() if t.strip()}
        for uk in ("Порожньо: беремо з категорії, далі з батьківської, далі зі способу доставки.",
                   "Вид шин/дисків береться з товару; якщо на товарі не вказано, то з цієї категорії, далі з "
                   "батьківської."):
            self.assertIn(uk, texts)
        labels = self.env["product.template"].with_context(lang="uk_UA").fields_get(
            ["np_cargo_type", "np_tires_wheels_id"], ["string", "selection"])
        self.assertEqual(labels["np_cargo_type"]["string"], "Тип вантажу НП")
        self.assertEqual(labels["np_tires_wheels_id"]["string"], "Вид шин/дисків")
        categ = self.env["product.category"].create({"name": "Посуд", "np_cargo_type": "Parcel"})
        product = self.env["product.template"].create({"name": "Чашка", "categ_id": categ.id})
        uk = product.with_context(lang="uk_UA")
        self.assertEqual(uk.np_cargo_preview, "Тип вантажу в ТТН: Посилки та вантажі (за категорією «Посуд»).")
        self.assertEqual(uk.np_cargo_type_placeholder, "Як у категорії: Посилки та вантажі")

    def test_cargo_branch_name_in_ukrainian(self):
        """19.0.1.50.1: a cargo branch says so in the list of branches, in Ukrainian."""
        product = self.env["product.product"].create({"name": "NP delivery", "type": "service"})
        carrier = self.env["delivery.carrier"].create({
            "name": "Nova Poshta", "delivery_type": "novaposhta", "product_id": product.id})
        self.env["np.warehouse.type"]._np_upsert(carrier, [{"Ref": "t-cargo", "Description": "Вантажне(ий)"}])
        city = self.env["np.city"].create({"name": "Хмельницький", "ref": "city-km"})
        wh = self.env["np.warehouse"].with_context(np_city_id=city.id)._np_upsert(carrier, [{
            "Ref": "w-2", "Description": "Відділення №2: вул. Геологів, 1", "TypeOfWarehouse": "t-cargo",
            "TotalMaxWeightAllowed": "1100"}])
        self.assertEqual(wh.with_context(lang="uk_UA").display_name,
                         "Відділення №2 (вантажне, до 1100 кг): вул. Геологів, 1")

    def test_change_waybill_in_ukrainian(self):
        """19.0.1.52.0: the button, 'Close' of the window, the reasons (mockup 38) and a refusal text of a
        code (a lazy translation in np_constants) read in Ukrainian."""
        below = self._texts("sale.order", "sale.view_order_form", "//div[@name='so_button_below_order_lines']")
        self.assertIn("Змінити ТТН", below)
        self.assertNotIn("Change waybill", below)
        footer = self._texts("choose.delivery.carrier", "delivery.choose_delivery_carrier_view_form", "//footer")
        self.assertIn("Закрити", footer)
        order = self.env["sale.order"].with_context(lang="uk_UA")
        self.assertEqual(order._np_several_waybills_text(),
                         "У замовленні кілька ТТН. Зміна доступна лише для замовлення з однією ТТН.")
        from ..models import np_constants as const
        carrier = self.env["delivery.carrier"].with_context(lang="uk_UA")
        self.assertEqual(carrier._np_code_text("20000200154"),
                         "Етикетку надруковано. Нова Пошта не дозволяє змінювати ТТН після друку.")
        self.assertIn("20000200154", const.UPDATE_ERROR_CODES)

    def test_cargo_type_by_goods_hints_in_ukrainian(self):
        """19.0.1.55.0: the hints of the window about the cargo type by the goods (mockup 44)."""
        ship = self.env["product.product"].create({"name": "NP delivery", "type": "service"})
        carrier = self.env["delivery.carrier"].create({
            "name": "Nova Poshta", "delivery_type": "novaposhta", "product_id": ship.id, "np_api_key_test": "k"})
        partner = self.env["res.partner"].create({"name": "Покупець"})
        Category = self.env["product.category"]
        dishes = Category.create({"name": "Посуд", "np_cargo_type": "Parcel"})
        tires = Category.create({"name": "Шини", "np_cargo_type": "TiresWheels"})
        Product = self.env["product.product"]
        cup = Product.create({"name": "Чашка", "type": "consu", "weight": 0.3, "categ_id": dishes.id})
        tire = Product.create({"name": "Шина", "type": "consu", "weight": 9.0, "categ_id": tires.id})

        def window(*products):
            order = self.env["sale.order"].create({"partner_id": partner.id, "order_line": [
                (0, 0, {"product_id": product.id, "product_uom_qty": 1}) for product in products]})
            return self.env["choose.delivery.carrier"].with_context(lang="uk_UA").new(
                {"order_id": order.id, "carrier_id": carrier.id})

        self.assertEqual(window(cup).np_cargo_auto_note, "Тип вантажу визначено за категорією «Посуд».")
        self.assertEqual(
            window(tire, cup).np_cargo_auto_warning,
            "У замовленні різні типи вантажу (Шини та диски, Посилки та вантажі). Обрано тип зі способу доставки: "
            "перевірте вручну. Для двох типів створіть окремі ТТН: після створення першої ТТН змініть тип у ТТН "
            "другої передачі (кнопка «Змінити ТТН»).")
        self.assertIn("Для «Шина» не вказано вид шин/дисків", window(tire).np_cargo_auto_warning)

    def test_return_docs_in_ukrainian(self):
        """19.0.1.56.0 (mockups 48/49): the row, the payer, the hints and the texts of the code."""
        window = "delivery.choose_delivery_carrier_view_form"
        hints = self._texts("choose.delivery.carrier", window, "//div[@name='np_hints']")
        self.assertIn("Зворотна доставка документів: НП поверне документи відправнику. Забирати їх для видачі "
                      "посилки одержувачу не обов’язково.", hints)
        self.assertIn("Вкажіть опис документів для зворотної доставки", hints)
        fields = self.env["choose.delivery.carrier"].with_context(lang="uk_UA").fields_get(
            ["np_return_docs", "np_return_docs_payer", "np_return_docs_text"], ["string", "selection"])
        self.assertEqual(fields["np_return_docs"]["string"], "Зворотна доставка документів")
        self.assertEqual(fields["np_return_docs_payer"]["string"], "Платник зворотної доставки")
        self.assertEqual(dict(fields["np_return_docs_payer"]["selection"]),
                         {"Sender": "Відправник", "Recipient": "Одержувач"})
        self.assertEqual(fields["np_return_docs_text"]["string"], "Додатково")
        wiz = self.env["choose.delivery.carrier"].with_context(lang="uk_UA")
        self.assertEqual(wiz.env._("Return delivery of documents, payer — %s", "Одержувач"),
                         "Зворотна доставка документів, платник — Одержувач")
        self.assertEqual(wiz.env._("Enter the description of the documents for the return delivery"),
                         "Вкажіть опис документів для зворотної доставки")
        self.assertEqual(wiz.env._("Documents"), "Документи")
