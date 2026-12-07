import logging
import re

import requests

from odoo import _, api, models
from odoo.exceptions import UserError

from . import np_constants as const

_logger = logging.getLogger(__name__)


class NpNetworkError(UserError):
    """The request may or may not have reached NP (timeout, broken connection).

    For read methods this is just "try again"; after a write the caller can ask NP what it has.
    """


class NpApiError(UserError):
    """Nova Poshta refused the request (success: false). `error_codes`: its errorCodes (strings), so a
    caller can show its own text for a known code; `np_text`: the errors of NP alone (without the method)."""

    def __init__(self, message, error_codes=(), np_text=""):
        super().__init__(message)
        self.error_codes = tuple(str(c) for c in error_codes or ())
        self.np_text = np_text or ""


class NpApiClient(models.AbstractModel):
    """The only place that talks HTTP to Nova Poshta."""
    _name = "np.api.client"
    _description = "Nova Poshta API client"

    @api.model
    def _get_endpoint(self, carrier):
        """Return (url, api_key) for the carrier's mode."""
        carrier.ensure_one()
        # Keys are readable by system admins only; the client acts on behalf of the module.
        carrier = carrier.sudo()
        if carrier.prod_environment:
            url, key = const.URL_PROD, carrier.np_api_key_prod
        else:
            url, key = carrier._np_emulator_base() + const.API_PATH, carrier.np_api_key_test
        if not key:
            raise UserError(_("Nova Poshta API key is not set in the delivery method '%s'.", carrier.name))
        return url, key

    @api.model
    def call(self, carrier, model, method, props=None):
        """Call one NP API method and return the `data` list of the response.

        Any network problem or NP error becomes a UserError with a readable text.
        """
        url, key = self._get_endpoint(carrier)
        return post_np(url, key, model, method, props, gettext=self.env._)

    @api.model
    def _np_orphan_cleanup(self, carrier, doc_ref, number):
        """Return a callback that deletes a just-created waybill if the transaction rolls back.

        Registered in cr.postrollback right after InternetDocument.save: when Odoo rolls back,
        NP still has the waybill and Odoo forgets it. The callback runs without the ORM
        (the transaction is gone), so url and key are captured now. Best effort, one attempt.
        """
        url, key = self._get_endpoint(carrier)

        def cleanup():
            try:
                post_np(url, key, "InternetDocument", "delete", {"DocumentRefs": doc_ref})
                _logger.warning("NP waybill %s (Ref %s) deleted: the Odoo transaction was rolled back",
                                number, doc_ref)
            except Exception as e:  # noqa: BLE001 - never break the rollback
                _logger.error("NP waybill %s (Ref %s) is orphaned (Odoo rolled back, delete failed: %s). "
                              "Delete it in the Nova Poshta account.", number, doc_ref,
                              scrub_secret(e, key))
        return cleanup

    @api.model
    def download_label(self, carrier, number, label_format):
        """Download the label PDF of a waybill. Returns bytes; errors become UserError.

        The API key is in the URL path: the URL is never logged nor put into messages,
        and any text that may contain it goes through scrub_secret().
        """
        _url, key = self._get_endpoint(carrier)
        path = const.LABEL_PATHS.get(label_format) or const.LABEL_PATHS["pdf_100x100"]
        host = const.LABEL_HOST_PROD if carrier.sudo().prod_environment else carrier._np_emulator_base()
        url = host + path.format(number=number, key=key)
        label = "label %s" % label_format
        try:
            response = requests.get(url, timeout=const.HTTP_TIMEOUT)
        except requests.RequestException as e:
            _logger.warning("NP %s: network error %s: %s", label, type(e).__name__,
                            scrub_secret(str(e), key))
            raise UserError(_("Cannot download the Nova Poshta label. Try again later."))
        content = response.content or b""
        if response.status_code != 200 or not content.startswith(b"%PDF"):
            _logger.warning("NP %s: no PDF (HTTP %s, %s bytes)", label, response.status_code, len(content))
            raise UserError(_(
                "Nova Poshta did not return a label for waybill %s. "
                "Check the label format in the delivery method.", scrub_secret(number, key)))
        _logger.info("NP %s: ok (%s bytes)", label, len(content))
        return content


def post_np(url, key, model, method, props=None, gettext=None):
    """POST one NP API method and return the `data` list. Errors become UserError.

    Module-level (no ORM) so it can also run in a rollback callback. `gettext` is env._
    (odoo._ only finds the language in its direct caller); without it texts stay English.
    """
    _ = gettext or _untranslated
    payload = {
        "apiKey": key,
        "modelName": model,
        "calledMethod": method,
        "methodProperties": props or {},
    }
    label = "%s.%s" % (model, method)
    try:
        response = requests.post(url, json=payload, timeout=const.HTTP_TIMEOUT)
    except requests.Timeout:
        _logger.warning("NP %s: timeout", label)
        raise NpNetworkError(_("Nova Poshta did not answer in time. Try again later."))
    except requests.RequestException as e:
        _logger.warning("NP %s: network error %s", label, type(e).__name__)
        raise NpNetworkError(_("Cannot reach Nova Poshta. Check the internet connection."))
    if response.status_code != 200:
        _logger.warning("NP %s: HTTP %s", label, response.status_code)
        raise UserError(_("Nova Poshta returned HTTP error %s.", response.status_code))
    try:
        result = response.json()
    except ValueError:
        _logger.warning("NP %s: response is not JSON", label)
        raise UserError(_("Nova Poshta returned an unreadable answer."))
    redirected = bool(response.history)
    if redirected:
        # Some NP answers (getWarehouses of some cities) are HTTP 303 to a cached file, which
        # `requests` follows. The file format is not documented: accept the plain list of data
        # as well as the usual answer.
        _logger.info("NP %s: answer read from a redirect (HTTP %s)", label, response.history[0].status_code)
        if isinstance(result, list):
            return result
    if not isinstance(result, dict):
        raise UserError(_("Nova Poshta returned an unreadable answer."))
    if redirected and "success" not in result and isinstance(result.get("data"), list):
        return result["data"]
    if not result.get("success"):
        errors = result.get("errors") or []
        text = "; ".join(str(e) for e in errors) or _("unknown error")
        codes = result.get("errorCodes") or []
        _logger.info("NP %s: error %s (codes %s)", label, text, codes)
        raise NpApiError(_("Nova Poshta error (%(method)s): %(text)s", method=label, text=text), codes,
                         np_text=text)
    _logger.info("NP %s: ok", label)
    return result.get("data") or []


def _untranslated(source, *args, **kwargs):
    return source % (args or kwargs) if (args or kwargs) else source


def scrub_secret(text, key):
    """Remove the API key (and anything after 'apiKey/' or 'apiKey=') from a text."""
    text = str(text or "")
    if key:
        text = text.replace(key, "***")
    return re.sub(r"(apiKey[/=])[^/&?\s\"'<>]+", r"\1***", text, flags=re.IGNORECASE)


class _ScrubApiKeyFilter(logging.Filter):
    """Removes 'apiKey/<key>' and 'apiKey=<key>' from log records of the HTTP libraries.

    The label URL holds the API key in its path (Nova Poshta API docs); urllib3 logs the request
    line at DEBUG ('"GET /orders/printMarking.../apiKey/<key> HTTP/1.1" 200') and redirects at INFO, so
    with --log-level=debug the key would reach the log. The record is rewritten, never dropped.
    """

    def filter(self, record):
        try:
            message = record.getMessage()
        except Exception:   # noqa: BLE001 - a broken record is not ours to fix
            return True
        clean = scrub_secret(message, None)
        if clean != message:
            record.msg, record.args = clean, ()
        return True


# loggers of the libraries `requests` uses; the filter is added once per process (module reloads in tests)
SCRUBBED_LOGGERS = ("urllib3.connectionpool", "urllib3.poolmanager", "urllib3.util.retry", "requests")


def _install_log_scrubber():
    for name in SCRUBBED_LOGGERS:
        target = logging.getLogger(name)
        if not any(isinstance(f, _ScrubApiKeyFilter) for f in target.filters):
            target.addFilter(_ScrubApiKeyFilter())


_install_log_scrubber()
