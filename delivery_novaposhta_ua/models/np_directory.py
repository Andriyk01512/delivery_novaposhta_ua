import logging
import re
import time

import psycopg2
from datetime import timedelta

from odoo import api, fields, models
from odoo.exceptions import UserError
from odoo.tools import mute_logger

from . import np_constants as const

_logger = logging.getLogger(__name__)

MIN_SEARCH_CHARS = 2
SEARCH_LIMIT = 20
WAREHOUSE_LIMIT = 50
# A text search of branches: pages of WAREHOUSE_LIMIT until a short page, at most this many.
WAREHOUSE_TEXT_MAX_PAGES = 4
# Rows of np.directory.query older than this are removed by the autovacuum.
QUERY_LOG_DAYS = 7
# "84", "№84", "№ 84", "Відділення 84", "Поштомат №1234": the number of a branch / parcel locker.
BRANCH_NUMBER_RE = re.compile(
    r"^\s*(?:(?:відділення|отделение|поштомат|почтомат|пункт|branch|parcel\s+locker)\s*)?№?\s*(\d{1,6})\s*$", re.I)
# Empty search (the whole city): pages of up to 500 branches (the maximum of getWarehouses) until an empty page;
# a safety stop for an API that ignores Page (the same page again) and for a runaway loop.
WAREHOUSE_PAGE_LIMIT = 500
WAREHOUSE_MAX_PAGES = 20
CACHE_DAYS = 1
# NP answered "To many requests": the live search of this delivery method is paused (cache only) for a while.
# Per process (a worker): enough to stop a burst of keystrokes.
RATE_LIMIT_PAUSE_SECONDS = 10
RATE_LIMIT_RE = re.compile(r"to+\s*many\s+requests", re.I)
_paused_until = {}   # (database, carrier id) -> time.monotonic() until which NP is not asked
# NP answer meaning "unknown model/method" (texts of the emulator are not known: be generous)
NOT_FOUND_RE = re.compile(r"not\s+found|unknown|no\s+such|does\s?n.t\s+exist|не\s+знайден|не\s+найден|невідом|неизвестн", re.I)


def branch_number(text):
    """The number of a branch typed alone or after the word ('84', '№84', 'Відділення 84'), else False."""
    match = BRANCH_NUMBER_RE.match(text or "")
    if not match:
        return False
    return match.group(1).lstrip("0") or "0"


def normalize_query(text):
    """The search text as it is remembered: lower case, single spaces."""
    return " ".join((text or "").casefold().split())


def _to_float(value):
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


def _to_flag(value):
    """NP flags are the strings "1" / "0" (a number or a boolean is accepted too)."""
    return str(value).strip().lower() in ("1", "true")


class NpDirectoryMixin(models.AbstractModel):
    """Common logic of the cached NP directories (cities, branches).

    Records are shared by all companies (NP directories are public data) but are kept
    separately for the test emulator and the production API (`prod_environment`),
    because their Refs differ.
    """
    _name = "np.directory.mixin"
    _description = "Nova Poshta directory cache (mixin)"

    ref = fields.Char(string="Nova Poshta Ref", required=True, index=True)
    prod_environment = fields.Boolean(string="Production data", default=False, index=True)

    def _np_context_carrier(self):
        """Find the delivery method whose key/mode is used for the live search.

        1. `np_carrier_id` from the field context (a saved record);
        2. `active_id` when the form was opened for a delivery method;
        3. otherwise the first Nova Poshta method of the allowed companies that has a key
           (a NEW unsaved method sends `id = false`, so the context alone is not enough).
        """
        Carrier = self.env["delivery.carrier"]
        ctx = self.env.context
        candidates = [ctx.get("np_carrier_id")]
        if ctx.get("active_model") == "delivery.carrier":
            candidates.append(ctx.get("active_id"))
        for carrier_id in candidates:
            if isinstance(carrier_id, int) and carrier_id:
                carrier = Carrier.browse(carrier_id).exists()
                if carrier and carrier.delivery_type == "novaposhta":
                    return carrier
        # only the methods of the companies the user works in now (never the key of another company)
        companies = self.env.companies.ids + [False]
        for carrier in Carrier.sudo().search([("delivery_type", "=", "novaposhta"), ("company_id", "in", companies)],
                                             order="id"):
            key = carrier.np_api_key_prod if carrier.prod_environment else carrier.np_api_key_test
            if key:
                _logger.info("NP %s search: no carrier in context, using '%s' (id %s)",
                             self._name, carrier.name, carrier.id)
                return carrier.with_env(self.env)
        _logger.warning("NP %s search: cannot determine the delivery method (context np_carrier_id=%r); "
                        "showing cache only", self._name, ctx.get("np_carrier_id"))
        return None

    def _np_upsert(self, carrier, items):
        """Create/update cached records from API items; return them (one per item, same order)."""
        raise NotImplementedError

    def _np_create_cached(self, vals):
        """Create one cached record (sudo). When a parallel request (two searches while typing) stored the
        same Ref first, unique(ref, prod_environment) refuses it: no error then, the record is only left out
        of this answer (the row of the other request is not visible in this transaction yet; the next search
        finds it). Returns the record, or an empty recordset."""
        try:
            # odoo.sql_db logs every refused INSERT as ERROR; this refusal is expected and handled below
            with mute_logger("odoo.sql_db"), self.env.cr.savepoint():
                return self.sudo().create(vals)
        except psycopg2.errors.UniqueViolation:
            _logger.info("NP %s %s: already stored by a parallel request", self._name, vals.get("ref"))
            return self.browse()

    def _np_fetch(self, carrier, name):
        """Return the API items for the typed text. Implemented by each directory."""
        raise NotImplementedError

    def _np_should_fetch(self, carrier, name):
        return len((name or "").strip()) >= MIN_SEARCH_CHARS

    def _np_local_domain(self, carrier):
        return [("prod_environment", "=", bool(carrier.prod_environment))] if carrier else []

    def _np_after_fetch(self, carrier, name):
        """Every request of a live search was answered (the answer may be empty)."""

    def _np_extra_domain(self):
        """Filter of the dropdown that comes from the context; applied to the live and cached results."""
        return []

    @api.model
    def name_search(self, name="", domain=None, operator="ilike", limit=100):
        # np_cache_only: a field outside the delivery (product, category) searches the cache by its own domain:
        # no delivery method is guessed (its mode would add its filter) and NP is never asked.
        carrier = None if self.env.context.get("np_cache_only") else self._np_context_carrier()
        name = (name or "").strip()
        found = self.browse()
        if carrier and not self._np_paused(carrier) and self._np_should_fetch(carrier, name):
            try:
                _logger.info("NP %s live search %r (carrier %s, %s)", self._name, name, carrier.id,
                             "prod" if carrier.prod_environment else "test")
                items = self._np_fetch(carrier, name)
                complete = True
                if isinstance(items, tuple):   # (items, every request answered)
                    items, complete = items
                found = self._np_upsert(carrier, items)
                if complete:
                    self._np_after_fetch(carrier, name)
            except UserError as e:
                # API is down or the key is wrong: the form must not break, show the cache.
                if RATE_LIMIT_RE.search(str(e.args[0] if e.args else "")):
                    self._np_pause(carrier)
                else:
                    _logger.warning("NP %s live search failed, showing cache: %s", self._name, e)
        if found:
            ordered = found.filtered_domain((domain or []) + self._np_extra_domain())
            return [(r.id, r.display_name) for r in ordered[:limit]]
        local = self._np_local_domain(carrier)
        return super().name_search(name, (domain or []) + local + self._np_extra_domain(), operator, limit)

    def _np_paused(self, carrier):
        """True while the live search of `carrier` is paused after "To many requests" of NP."""
        return _paused_until.get((self.env.cr.dbname, carrier.id), 0) > time.monotonic()

    def _np_pause(self, carrier):
        """NP said "To many requests": no live search of `carrier` for RATE_LIMIT_PAUSE_SECONDS, the saved
        data is shown; the user gets a short notice instead of an error."""
        _paused_until[(self.env.cr.dbname, carrier.id)] = time.monotonic() + RATE_LIMIT_PAUSE_SECONDS
        _logger.info("NP %s live search: too many requests, paused for %s s (carrier %s)",
                     self._name, RATE_LIMIT_PAUSE_SECONDS, carrier.id)
        user = self.env.user
        if hasattr(user, "_bus_send"):
            user._bus_send("simple_notification", {
                "type": "warning", "sticky": False, "title": self.env._("Nova Poshta"),
                "message": self.env._(
                    "Nova Poshta received too many requests. The list shows the saved data; the search in "
                    "Nova Poshta resumes in %s seconds.", RATE_LIMIT_PAUSE_SECONDS),
            })

    @api.model
    def web_name_search(self, name, specification, domain=None, operator="ilike", limit=100):
        # Deliberately not @api.readonly: searching stores what NP returned.
        id_name_pairs = self.name_search(name, domain, operator, limit)
        records = self.browse([i for i, _n in id_name_pairs])
        if len(specification) == 1 and "display_name" in specification:
            return [{
                "id": r.id,
                "display_name": r.display_name,
                "__formatted_display_name": r.with_context(formatted_display_name=True).display_name,
            } for r in records]
        return records.web_read(specification)


class NpDirectoryQuery(models.Model):
    """When NP last answered a live search: the directory, the mode, the city, the class asked and the text
    ('' = the whole city). The cache is fresh for this very request only, not for others that happen to find
    the same rows (they may be the first page of another text)."""
    _name = "np.directory.query"
    _description = "Nova Poshta directory request"

    model = fields.Char(required=True)
    prod_environment = fields.Boolean()
    city_id = fields.Many2one("np.city", required=True, ondelete="cascade", index=True)
    scope = fields.Char(required=True, help="Class asked: branch / postomat; 'any'.")
    query = fields.Char(required=True, help="Normalized text; '*' = the whole city (a text of 1 character "
                                            "is never asked).")
    fetched_date = fields.Datetime(required=True)

    _query_uniq = models.Constraint(
        "unique(model, prod_environment, city_id, scope, query)", "This request is already remembered.")

    @api.model
    def _np_key(self, scope, name):
        return scope or "any", normalize_query(name) or "*"

    def _np_domain(self, model, carrier, city, scope, name):
        scope, query = self._np_key(scope, name)
        return [("model", "=", model), ("prod_environment", "=", bool(carrier.prod_environment)),
                ("city_id", "=", city.id), ("scope", "=", scope), ("query", "=", query)]

    @api.model
    def _np_is_fresh(self, model, carrier, city, scope, name):
        cutoff = fields.Datetime.now() - timedelta(days=CACHE_DAYS)
        return bool(self.sudo().search_count(self._np_domain(model, carrier, city, scope, name)
                                             + [("fetched_date", ">=", cutoff)], limit=1))

    @api.model
    def _np_remember(self, model, carrier, city, scope, name):
        now = fields.Datetime.now()
        row = self.sudo().search(self._np_domain(model, carrier, city, scope, name), limit=1)
        if row:
            row.fetched_date = now
            return
        scope, query = self._np_key(scope, name)
        try:
            with mute_logger("odoo.sql_db"), self.env.cr.savepoint():
                self.sudo().create({"model": model, "prod_environment": bool(carrier.prod_environment),
                                    "city_id": city.id, "scope": scope, "query": query, "fetched_date": now})
        except psycopg2.errors.UniqueViolation:
            pass   # a parallel search remembered it first

    @api.autovacuum
    def _gc_np_queries(self):
        self.sudo().search([("fetched_date", "<", fields.Datetime.now() - timedelta(days=QUERY_LOG_DAYS))]).unlink()


class NpCity(models.Model):
    _name = "np.city"
    _inherit = "np.directory.mixin"
    _description = "Nova Poshta city"
    _order = "name"

    name = fields.Char(required=True, index=True)
    area = fields.Char(string="Region")

    _ref_env_uniq = models.Constraint(
        "unique(ref, prod_environment)", "This city is already stored.")

    @api.depends("name", "area")
    def _compute_display_name(self):
        for city in self:
            city.display_name = "%s (%s)" % (city.name, city.area) if city.area else city.name

    def _np_fetch(self, carrier, name):
        return self.env["np.api.client"].call(
            carrier, "Address", "getCities", {"FindByString": name, "Limit": SEARCH_LIMIT})

    def _np_upsert(self, carrier, items):
        env_flag = bool(carrier.prod_environment)
        refs = [i["Ref"] for i in items if i.get("Ref")]
        existing = {c.ref: c for c in self.sudo().search(
            [("ref", "in", refs), ("prod_environment", "=", env_flag)])}
        result = self.browse()
        for item in items:
            ref = item.get("Ref")
            if not ref:
                continue
            vals = {"name": item.get("Description") or ref, "area": item.get("AreaDescription") or False}
            rec = existing.get(ref)
            if rec:
                changed = {k: v for k, v in vals.items() if rec[k] != v}
                if changed:
                    rec.write(changed)
            else:
                rec = self._np_create_cached(dict(vals, ref=ref, prod_environment=env_flag))
                if not rec:
                    continue
                existing[ref] = rec
            result |= rec
        return result.with_env(self.env)


class NpWarehouseType(models.Model):
    """Types of branches of Address.getWarehouseTypes (a branch, a parcel locker, ...).

    NP gives only a Ref and a name, so the class (branch / parcel locker / other) is found
    by the name; the class can be set by hand when the name is not recognised. Refs are
    never written in the code (Nova Poshta API docs).
    """
    _name = "np.warehouse.type"
    _inherit = "np.directory.mixin"
    _description = "Nova Poshta branch type"
    _order = "name"

    name = fields.Char(required=True, index=True)
    kind_manual = fields.Selection(
        const.WAREHOUSE_KINDS, string="Class (manual)",
        help="Set it when the class found by the name is wrong or empty. It has priority.")
    kind = fields.Selection(
        const.WAREHOUSE_KINDS, string="Class", compute="_compute_kind", store=True,
        help="Class found by the name of the type, or the manual one.")
    is_cargo = fields.Boolean(
        string="Cargo branches", compute="_compute_is_cargo", store=True,
        help="Branches of this type take heavy cargo (the name of the type says it); shown in the name of the "
             "branch.")

    _ref_env_uniq = models.Constraint(
        "unique(ref, prod_environment)", "This branch type is already stored.")

    @api.model
    def _np_kind_by_name(self, name):
        """Class by the name of the type: a parcel locker by its words, any other type is a branch (the live
        types "Поштове(ий)" and "Вантажне(ий)" do not say "відділення"); False only without a name."""
        text = (name or "").casefold()
        if not text.strip():
            return False
        if any(word in text for word in const.POSTOMAT_WORDS):
            return "postomat"
        return "branch"

    @api.depends("name", "kind_manual")
    def _compute_kind(self):
        for rec in self:
            rec.kind = rec.kind_manual or self._np_kind_by_name(rec.name)

    @api.depends("name", "kind")
    def _compute_is_cargo(self):
        for rec in self:
            text = (rec.name or "").casefold()
            rec.is_cargo = rec.kind == "branch" and any(word in text for word in const.CARGO_BRANCH_WORDS)

    def _np_should_fetch(self, carrier, name):
        # No search on the NP side: ask NP only when nothing is cached yet for this mode.
        return not self.sudo().search_count([("prod_environment", "=", bool(carrier.prod_environment))])

    def _np_fetch(self, carrier, name):
        return self.env["np.api.client"].call(carrier, "Address", "getWarehouseTypes", {})

    def _np_upsert(self, carrier, items):
        env_flag = bool(carrier.prod_environment)
        refs = [i["Ref"] for i in items if isinstance(i, dict) and i.get("Ref")]
        existing = {t.ref: t for t in self.sudo().search(
            [("ref", "in", refs), ("prod_environment", "=", env_flag)])}
        result = self.browse()
        for item in items:
            ref = isinstance(item, dict) and item.get("Ref")
            if not ref:
                continue
            vals = {"name": item.get("Description") or ref}
            rec = existing.get(ref)
            if rec:
                rec.write(vals)
            else:
                rec = self._np_create_cached(dict(vals, ref=ref, prod_environment=env_flag))
                if not rec:
                    continue
                existing[ref] = rec
            result |= rec
        return result.with_env(self.env)

    @api.model
    def _np_ensure_loaded(self, carrier):
        """Load the types once per mode when the cache is empty; never raises.

        A failed load (the emulator may not have the method) is not repeated for an hour,
        so a branch search does not send one more request every time.
        """
        if not carrier or not self._np_should_fetch(carrier, ""):
            return
        failed = self.env.registry.__dict__.setdefault("_np_types_failed", {})
        key = bool(carrier.prod_environment)
        if failed.get(key) and failed[key] > fields.Datetime.now() - timedelta(hours=1):
            return
        try:
            self._np_upsert(carrier, self._np_fetch(carrier, ""))
        except UserError as e:
            _logger.info("NP branch types were not loaded: %s", e)
            failed[key] = fields.Datetime.now()
        else:
            failed.pop(key, None)


class NpWarehouse(models.Model):
    _name = "np.warehouse"
    _inherit = "np.directory.mixin"
    _description = "Nova Poshta branch"
    _order = "number, name"

    name = fields.Char(required=True, index=True)
    number = fields.Char()
    type_of_warehouse = fields.Char(
        string="Type", help="Value as returned by NP: the Ref of the type (the emulator gives a word, e.g. Branch).")
    type_id = fields.Many2one("np.warehouse.type", string="Branch type", ondelete="set null", index=True)
    category_of_warehouse = fields.Char(string="Category")
    post_machine_type = fields.Char(string="Parcel locker type")
    deny_to_select = fields.Boolean(
        string="Not selectable", help="NP does not allow a waybill to or from this branch (DenyToSelect).")
    only_receiving = fields.Boolean(
        string="Only receiving", help="The branch only hands out parcels, it does not accept them (OnlyReceivingParcel).")
    max_declared_cost = fields.Float(
        string="Max declared value, UAH", help="0 = no limit given by NP (MaxDeclaredCost).")
    kind = fields.Selection(
        const.WAREHOUSE_KINDS, string="Class", compute="_compute_kind", store=True, index=True,
        help="Branch or parcel locker. Found by the type of the branch, then by its category and "
             "parcel locker type, then by the name.")
    city_id = fields.Many2one("np.city", required=True, ondelete="cascade", index=True)
    max_weight_total = fields.Float(string="Max total weight, kg", help="0 = no limit given by NP.")
    max_weight_place = fields.Float(string="Max weight per place, kg", help="0 = no limit given by NP.")
    sending_dimensions = fields.Char(string="Sending dimension limits")
    receiving_dimensions = fields.Char(string="Receiving dimension limits")
    fetched_date = fields.Datetime(string="Last refreshed", default=fields.Datetime.now)

    _ref_env_uniq = models.Constraint(
        "unique(ref, prod_environment)", "This branch is already stored.")

    @api.depends("name", "city_id.name", "type_id.is_cargo", "max_weight_total", "max_weight_place")
    @api.depends_context("np_with_city")
    def _compute_display_name(self):
        """'City, name' with the context key np_with_city (lists of points of several cities). A cargo branch
        says so: 'Відділення №2 (вантажне, до 1100 кг): вул. …' (_np_cargo_name)."""
        with_city = self.env.context.get("np_with_city")
        for wh in self:
            name = wh._np_cargo_name()
            wh.display_name = ("%s, %s" % (wh.city_id.name, name)
                               if with_city and wh.city_id and name else name)

    def _np_cargo_name(self):
        """The name with the type and the weight limit of a cargo branch in brackets, before the address:
        'Відділення №2 (вантажне, до 1100 кг): вул. Геологів, 1'. A name that already gives the weight
        ('Відділення №21 (до 200 кг): …') gets the type in those brackets. Other branches: the name."""
        self.ensure_one()
        name = self.name or ""
        if not (self.type_id.is_cargo and name):
            return name
        cargo = self.env._("cargo")
        given = re.search(r"\((до [^()]*кг)\)", name)
        if given:
            return name[:given.start()] + "(%s, %s)" % (cargo, given.group(1)) + name[given.end():]
        limit = max(self.max_weight_place, self.max_weight_total)
        tag = "(%s)" % (self.env._("%(cargo)s, up to %(weight)s kg", cargo=cargo, weight="%g" % limit)
                        if limit else cargo)
        head, sep, tail = name.partition(":")
        return "%s %s%s%s" % (head.rstrip(), tag, sep, tail) if sep else "%s %s" % (name, tag)

    @api.depends("type_id.kind", "category_of_warehouse", "post_machine_type", "name")
    def _compute_kind(self):
        for wh in self:
            wh.kind = wh._np_classify()

    def _np_classify(self):
        """Branch / parcel locker / other, a chain of three tries (no Ref is hardcoded):

        1. the name of the type from getWarehouseTypes (or the class set by hand);
        2. the fields of the branch: a filled parcel locker type, or the category;
        3. the name of the branch starting with the word "Поштомат".
        A branch that shows no sign of a parcel locker is a branch.
        """
        self.ensure_one()
        if self.type_id.kind:
            return self.type_id.kind
        category = (self.category_of_warehouse or "").casefold()
        machine = (self.post_machine_type or "").strip().casefold()
        if machine and machine != "none" or any(w in category for w in const.POSTOMAT_WORDS):
            return "postomat"
        if (self.name or "").strip().casefold().startswith(const.POSTOMAT_WORDS):
            return "postomat"
        return "branch"

    def _np_city(self):
        city_id = self.env.context.get("np_city_id")
        return self.env["np.city"].browse(city_id).exists() if isinstance(city_id, int) else self.env["np.city"]

    def _np_kind(self):
        """Class asked by the field (context np_warehouse_kind): 'branch', 'postomat' or False (any)."""
        kind = self.env.context.get("np_warehouse_kind")
        return kind if kind in ("branch", "postomat") else False

    def _np_extra_domain(self):
        """Branches NP does not allow to choose are never shown; the class comes from the field context.

        `np_warehouse_sending` (the sender branch of the delivery method): only the branches
        that accept parcels.
        """
        domain = [("deny_to_select", "=", False)]
        if self._np_kind():
            domain.append(("kind", "=", self._np_kind()))
        if self.env.context.get("np_warehouse_sending"):
            domain.append(("only_receiving", "=", False))
        return domain

    def _np_scope(self):
        """What a request of this field asks NP: the class ('branch' / 'postomat'), '' for any."""
        return self._np_kind() or ""

    def _np_should_fetch(self, carrier, name):
        """Ask NP unless this very request (city, class, text) was answered by NP less than CACHE_DAYS ago,
        or the whole city was. Cached branches that only look like the answer say nothing: the cache may
        hold the first page of another text. A number ('84', '№84', 'Відділення 84'): NP is asked unless
        that branch is cached and fresh."""
        city = self._np_city()
        if not city:
            return False
        name = (name or "").strip()
        if name and len(name) < MIN_SEARCH_CHARS:
            return False
        Query = self.env["np.directory.query"]
        key = (self._name, carrier, city, self._np_scope())
        if not name:
            return not Query._np_is_fresh(*key, "")
        number = branch_number(name)
        if number:
            domain = [("city_id", "=", city.id), ("prod_environment", "=", bool(carrier.prod_environment)),
                      ("number", "=", number)] + self._np_extra_domain()
            exact = self.sudo().search(domain)
            cutoff = fields.Datetime.now() - timedelta(days=CACHE_DAYS)
            return not exact or any(not w.fetched_date or w.fetched_date < cutoff for w in exact)
        return not (Query._np_is_fresh(*key, name) or Query._np_is_fresh(*key, ""))

    def _np_after_fetch(self, carrier, name):
        if self._np_city():
            self.env["np.directory.query"]._np_remember(self._name, carrier, self._np_city(), self._np_scope(), name)

    @api.model
    def name_search(self, name="", domain=None, operator="ilike", limit=100):
        """A number of a branch puts that branch first (its name 'Відділення №84: …' does not contain the
        typed 'Відділення 84')."""
        result = super().name_search(name, domain, operator, limit)
        number = branch_number(name)
        city = self._np_city()
        if not number or not city:
            return result
        carrier = None if self.env.context.get("np_cache_only") else self._np_context_carrier()
        exact = self.search((domain or []) + self._np_local_domain(carrier) + self._np_extra_domain()
                            + [("number", "=", number)])
        if not exact:
            return result
        rest = [pair for pair in result if pair[0] not in exact.ids]
        return ([(r.id, r.display_name) for r in exact] + rest)[:limit]

    def _np_local_domain(self, carrier):
        domain = super()._np_local_domain(carrier)
        city = self._np_city()
        return domain + [("city_id", "=", city.id)] if city else domain

    def _np_fetch(self, carrier, name, by_text=False):
        """Branches of the city from NP -> (items, every request answered). `by_text`: a number as a text.

        A text: FindByString, pages of WAREHOUSE_LIMIT until a short page (at most WAREHOUSE_TEXT_MAX_PAGES).
        A number: WarehouseId (Nova Poshta API docs: the search of a branch by its number), one page.
        Empty search (the whole city): pages of 500 until a short or empty page (Nova Poshta API docs: up to
        500 per page, the answer is limited, separate requests per type are advised).
        Filtered by every type of the class of the field (one request per type: the filter takes one Ref), so
        every kind of branch of the class is asked (cargo, up to 30 kg, ...); without known types (emulator)
        no filter.

        Errors: the first request that fails raises (name_search shows the cache, nothing is removed); a later
        page or type that fails stops there and keeps what came (a warning in the log, not remembered)."""
        Type = self.env["np.warehouse.type"]
        Type._np_ensure_loaded(carrier)
        props = {"CityRef": self._np_city().ref}
        number = branch_number(name) if name and not by_text else False
        if number:
            props["WarehouseId"] = number
            page_limit, max_pages = WAREHOUSE_LIMIT, 1
        elif name:
            props["FindByString"] = name
            page_limit, max_pages = WAREHOUSE_LIMIT, WAREHOUSE_TEXT_MAX_PAGES
        else:
            page_limit, max_pages = WAREHOUSE_PAGE_LIMIT, WAREHOUSE_MAX_PAGES
        kind = self._np_kind()
        type_refs = Type.sudo().search([
            ("prod_environment", "=", bool(carrier.prod_environment)), ("kind", "=", kind)]).mapped("ref") \
            if kind else []
        items, seen, complete = [], set(), True
        for type_ref in type_refs or [None]:
            query = dict(props, TypeOfWarehouseRef=type_ref) if type_ref else dict(props)
            try:
                rows, done = self._np_fetch_pages(carrier, query, page_limit, max_pages, seen)
            except UserError:
                if not items:
                    raise
                _logger.warning("NP branches of %s: a request failed, keeping the %s branches that came",
                                self._np_city().name, len(items), exc_info=True)
                complete = False
                break
            items += rows
            complete = complete and done
        if number and not any(str(i.get("Number") or "").lstrip("0") == number for i in items):
            # WarehouseId is not checked on the live API (development notes): the number as a text then
            more, done = self._np_fetch(carrier, "%s" % number, by_text=True)
            return items + [i for i in more if i["Ref"] not in seen], complete and done
        return items, complete

    def _np_fetch_pages(self, carrier, props, page_limit, max_pages, seen):
        """getWarehouses of one query, pages of `page_limit` until a short or empty page, a page with nothing
        new (an API that ignores Page) or `max_pages`. `seen`: Refs already taken (shared).
        Returns (new items, every page answered)."""
        client = self.env["np.api.client"]
        result = []
        for page in range(1, max_pages + 1):
            try:
                rows = client.call(carrier, "Address", "getWarehouses",
                                   dict(props, Page=str(page), Limit=str(page_limit)))
            except UserError:
                if not result:
                    raise
                _logger.warning("NP branches: page %s failed, keeping %s branches", page, len(result), exc_info=True)
                return result, False
            rows = [i for i in rows or [] if isinstance(i, dict) and i.get("Ref")]
            new = [i for i in rows if i["Ref"] not in seen]
            seen.update(i["Ref"] for i in new)
            result += new
            if not new or len(rows) < page_limit:   # the end, or the same page again (Page is ignored)
                break
        return result, True

    def _np_upsert(self, carrier, items):
        city = self._np_city()
        env_flag = bool(carrier.prod_environment)
        refs = [i["Ref"] for i in items if i.get("Ref")]
        existing = {w.ref: w for w in self.sudo().search(
            [("ref", "in", refs), ("prod_environment", "=", env_flag)])}
        now = fields.Datetime.now()
        types = {t.ref: t for t in self.env["np.warehouse.type"].sudo().search(
            [("prod_environment", "=", env_flag)])}
        result = self.browse()
        for item in items:
            ref = item.get("Ref")
            if not ref:
                continue
            type_ref = item.get("TypeOfWarehouse") or False
            vals = {
                "name": item.get("Description") or ref,
                "number": item.get("Number") or False,
                "type_of_warehouse": type_ref,
                "type_id": types[type_ref].id if type_ref in types else False,
                "category_of_warehouse": item.get("CategoryOfWarehouse") or False,
                "post_machine_type": item.get("PostMachineType") or False,
                "deny_to_select": _to_flag(item.get("DenyToSelect")),
                "only_receiving": _to_flag(item.get("OnlyReceivingParcel")),
                "max_declared_cost": _to_float(item.get("MaxDeclaredCost")),
                "city_id": city.id,
                "max_weight_total": _to_float(item.get("TotalMaxWeightAllowed")),
                "max_weight_place": _to_float(item.get("PlaceMaxWeightAllowed")),
                "sending_dimensions": _dimensions(item.get("SendingLimitationsOnDimensions")),
                "receiving_dimensions": _dimensions(item.get("ReceivingLimitationsOnDimensions")),
                "fetched_date": now,
            }
            rec = existing.get(ref)
            if rec:
                rec.write(vals)
            else:
                rec = self._np_create_cached(dict(vals, ref=ref, prod_environment=env_flag))
                if not rec:
                    continue
                existing[ref] = rec
            result |= rec
        return result.with_env(self.env)


def _dimensions(value):
    """Dimension limits arrive as a dict (Width/Height/Length); keep them readable."""
    if isinstance(value, dict):
        return ", ".join("%s: %s" % (k, v) for k, v in value.items()) or False
    return str(value) if value else False


class NpTiresWheels(models.Model):
    """Kinds of tires and wheels of Common.getTiresWheelsList (cargo type "Tires and wheels").

    The directory is small and has no search parameter: it is loaded whole by the button of
    the delivery method, the dropdown searches the cache. Fields are from the NP documentation
    (Nova Poshta API docs). DescriptionRu is not stored.
    """
    _name = "np.tires.wheels"
    _inherit = "np.directory.mixin"
    _description = "Nova Poshta tires and wheels"
    _order = "name"

    name = fields.Char(required=True, index=True)
    weight = fields.Float(string="Weight of one item, kg", digits=(16, 3))
    kind = fields.Selection([("Tires", "Tires"), ("Wheels", "Wheels")], string="Kind")

    _ref_env_uniq = models.Constraint(
        "unique(ref, prod_environment)", "This tires/wheels kind is already stored.")

    @api.depends("name", "kind")
    def _compute_display_name(self):
        """The name of the directory, with the kind when the name does not say it: the live API gives
        "Шина легкова R 13-14", the emulator only "R14" for a tire and for a wheel alike."""
        words = {"Tires": self.env._("tire"), "Wheels": self.env._("wheel")}
        for rec in self:
            name = rec.name or ""
            said = name.casefold().startswith(("шина", "диск", "tire", "wheel"))
            rec.display_name = "%s: %s" % (name, words[rec.kind]) if rec.kind in words and not said else name

    def _np_for_mode(self, carrier):
        """This kind in the directory of the mode of the delivery method: itself, else the kind of that mode
        with the same Ref (the product keeps a production kind; a test delivery method needs its own record),
        else empty. Nothing is asked from NP."""
        self.ensure_one()
        prod = bool(carrier.prod_environment)
        if self.prod_environment == prod:
            return self
        same = self.sudo().search([("ref", "=", self.ref), ("prod_environment", "=", prod)], limit=1)
        return self.browse(same.ids)

    def _np_should_fetch(self, carrier, name):
        # No search on the NP side: ask NP only when nothing is cached yet for this mode.
        return not self.sudo().search_count([("prod_environment", "=", bool(carrier.prod_environment))])

    def _np_fetch(self, carrier, name):
        client = self.env["np.api.client"]
        try:
            return client.call(carrier, "Common", "getTiresWheelsList", {})
        except UserError as e:
            # The documentation names the model CommonGeneral; retry with it only when NP
            # says the model/method is unknown (not for a wrong key or a network error).
            if not NOT_FOUND_RE.search(str(e.args[0] if e.args else "")):
                raise
            _logger.info("NP Common.getTiresWheelsList not found, retrying with CommonGeneral")
            return client.call(carrier, "CommonGeneral", "getTiresWheelsList", {})

    def _np_upsert(self, carrier, items):
        env_flag = bool(carrier.prod_environment)
        refs = [i["Ref"] for i in items if isinstance(i, dict) and i.get("Ref")]
        existing = {d.ref: d for d in self.sudo().search(
            [("ref", "in", refs), ("prod_environment", "=", env_flag)])}
        result = self.browse()
        for item in items:
            ref = isinstance(item, dict) and item.get("Ref")
            if not ref:
                continue
            kind = item.get("DescriptionType")
            vals = {
                "name": item.get("Description") or ref,
                "weight": _to_float(item.get("Weight")),
                "kind": kind if kind in ("Tires", "Wheels") else False,
            }
            rec = existing.get(ref)
            if rec:
                rec.write(vals)
            else:
                rec = self._np_create_cached(dict(vals, ref=ref, prod_environment=env_flag))
                if not rec:
                    continue
                existing[ref] = rec
            result |= rec
        return result.with_env(self.env)


class NpStreet(models.Model):
    """Streets of a city (Address.getStreet), cached on demand like the cities: what the live
    search found is stored, the whole directory is never loaded. Separate per mode (prod_environment).
    The emulator has no streets (emulator probes): the search simply finds nothing there.
    """
    _name = "np.street"
    _inherit = "np.directory.mixin"
    _description = "Nova Poshta street"
    _order = "name"

    name = fields.Char(required=True, index=True)
    street_type = fields.Char(string="Street type")
    city_id = fields.Many2one("np.city", string="City", required=True, ondelete="cascade", index=True)

    _ref_env_uniq = models.Constraint(
        "unique(ref, prod_environment)", "This street is already stored.")

    @api.depends("name", "street_type")
    def _compute_display_name(self):
        for street in self:
            street.display_name = " ".join(p for p in (street.street_type, street.name) if p)

    def _np_city(self):
        city_id = self.env.context.get("np_city_id")
        return self.env["np.city"].browse(city_id).exists() if isinstance(city_id, int) else self.env["np.city"]

    def _np_should_fetch(self, carrier, name):
        # getStreet needs FindByString (Nova Poshta API docs) and a city
        return bool(self._np_city()) and super()._np_should_fetch(carrier, name)

    def _np_local_domain(self, carrier):
        domain = super()._np_local_domain(carrier)
        city = self._np_city()
        return domain + [("city_id", "=", city.id)] if city else domain

    def _np_fetch(self, carrier, name):
        return self.env["np.api.client"].call(carrier, "Address", "getStreet", {
            "CityRef": self._np_city().ref, "FindByString": name, "Page": "1", "Limit": str(SEARCH_LIMIT)})

    def _np_upsert(self, carrier, items):
        env_flag = bool(carrier.prod_environment)
        city = self._np_city()
        refs = [i["Ref"] for i in items if isinstance(i, dict) and i.get("Ref")]
        existing = {s.ref: s for s in self.sudo().search(
            [("ref", "in", refs), ("prod_environment", "=", env_flag)])}
        result = self.browse()
        for item in items:
            ref = isinstance(item, dict) and item.get("Ref")
            if not ref:
                continue
            vals = {"name": item.get("Description") or ref, "street_type": item.get("StreetsType") or False,
                    "city_id": city.id}
            rec = existing.get(ref)
            if rec:
                changed = {k: v for k, v in vals.items() if (rec[k].id if k == "city_id" else rec[k]) != v}
                if changed:
                    rec.write(changed)
            else:
                rec = self._np_create_cached(dict(vals, ref=ref, prod_environment=env_flag))
                if not rec:
                    continue
                existing[ref] = rec
            result |= rec
        return result.with_env(self.env)
