import re
import time
from decimal import Decimal
from typing import Optional

from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

from fintself.core.exceptions import (
    DataExtractionError,
    TransferDeclined,
    TransferError,
)
from fintself.core.models import TransferRequest, TransferSummary
from fintself.core.rut import normalize_rut
from fintself.scrapers.cl.bice import BiceScraper
from fintself.transfers.base import (
    SecondFactorCallback,
    SecondFactorChallenge,
    TransferCapable,
)
from fintself.utils.logging import logger


class BiceTransferScraper(TransferCapable, BiceScraper):
    """Transfers from a Banco Bice checking account to a registered recipient.

    Only recipients already registered in Bice's website are supported:
    registering a new one needs its own second factor and is left to the user.

    Bice has no confirmation page: everything happens in the "Transferir a
    terceros" form, and its "Autorizar con BICE Pass" button sends the
    request to the phone. So the summary is read from the filled form (the
    selected recipient card and the amount field) before that click.

    Selectors come from captures of the live site (Nov 2026), except the
    success screen after approving in BICE Pass, which was not captured yet.
    """

    SELECTORS = {
        # Dashboard → "Accesos directos" → Transferir (a span, not a link).
        "transfer_menu": "app-direct-access :text-is('Transferir')",
        "transfer_form_ready": ":text-is('¿A quién quieres transferir?')",
        # Recipient dropdown: click the placeholder, then search and pick a row.
        # The same text is also in a hidden floating label: only the visible one.
        "recipient_dropdown": ":text-is('Busca por nombre, RUT, banco o cuenta'):visible",
        "recipient_search": "input.input:visible",
        "recipient_rows": "li.li-filter:visible",
        # Card shown once a recipient is chosen: h5 name + "Label: value" rows
        # (rows are searched inside the closest ancestor of the h5 with an li).
        "selected_name": "h5.subheading",
        "selected_rows": "li",
        "origin_account": ":text-matches('^Cuenta .*N°'):visible",
        # Amount and message.
        "amount_input": "input#Monto-field",
        "message_input": "input#Mensaje-field",
        # Final button: sends the request to BICE Pass. Disabled until valid.
        "submit": "button:has-text('Autorizar con BICE Pass')",
        "submit_enabled": "button:has-text('Autorizar con BICE Pass'):not(.is-disabled)",
        # Second factor.
        "second_factor_app_prompt": ":text('Autoriza la transferencia con')",
        "second_factor_code_input": "input[name='otp'], input[autocomplete='one-time-code']",
        "second_factor_code_submit": "button:has-text('Validar'):visible, button:has-text('Confirmar'):visible",
        # Rejected in the app: "Cancelaste la transferencia." + "Volver a intentar".
        "declined": ":text-matches('cancelaste la transferencia|rechaza', 'i'):visible",
        # TODO(verificar): success screen after approving, not captured yet.
        "receipt_ready": ":text-matches('exitosa|realizada con [eé]xito|comprobante', 'i'):visible",
        "receipt_id": "text=/N[°º] de (operaci[oó]n|transacci[oó]n|comprobante)/",
    }

    # Labels (lowercase, partial) used to map summary rows to fields.
    SUMMARY_LABELS = {
        "amount": ("monto",),
        "destination_rut": ("rut",),
        "destination_account": ("cuenta destino", "n° de cuenta", "número de cuenta"),
        "destination_name": ("nombre", "destinatario"),
        "destination_bank": ("banco",),
        "origin_account": ("cuenta origen", "desde"),
    }

    SECOND_FACTOR_TIMEOUT_MS = 180_000
    # While waiting for BICE Pass, save a snapshot each time the screen changes.
    MAX_WAITING_SNAPSHOTS = 15
    # Contacts take a few seconds to load (and to filter after a search).
    RECIPIENTS_TIMEOUT_MS = 20_000
    RECIPIENTS_POLL_MS = 200

    # ------------------------------------------------------------------

    def _close_popups(self) -> None:
        super()._close_popups()
        # Pre-approved credit offer modal shown on the dashboard.
        page = self._ensure_page()
        close = page.locator("button.close[aria-label='Close']")
        try:
            if close.first.is_visible(timeout=2000):
                logger.info("Closing dashboard offer modal.")
                self._click(close)
        except Exception as e:
            logger.warning(f"Ignored error while closing offer modal: {e}")

    # Inside the transfer form there are no human-like pauses, hovers or forced
    # scrolls: they added seconds and made the page jump up and down. Playwright
    # still waits for each element and scrolls only if it is out of view.

    def _form_click(self, target, what: str) -> None:
        page = self._ensure_page()
        locator = page.locator(target) if isinstance(target, str) else target
        try:
            locator.first.click(timeout=self.default_timeout)
        except PlaywrightTimeoutError as e:
            raise DataExtractionError(f"Timeout clicking {what}") from e

    def _form_type(self, selector: str, text: str, what: str) -> None:
        """Clears the field and types the text (keystrokes, so input masks react)."""
        field = self._ensure_page().locator(selector).first
        try:
            field.fill("", timeout=self.default_timeout)
            field.press_sequentially(text, timeout=self.default_timeout)
        except PlaywrightTimeoutError as e:
            raise DataExtractionError(f"Timeout typing into {what}") from e

    def _prepare_transfer(self, request: TransferRequest) -> None:
        page = self._ensure_page()
        sel = self.SELECTORS
        self._close_popups()

        logger.info("Opening transfer form.")
        self._click(sel["transfer_menu"])
        self._wait_for_selector(sel["transfer_form_ready"], timeout_override=30000)
        self._save_debug_info("transfer_01_form")

        logger.info("Selecting registered recipient.")
        self._form_click(sel["recipient_dropdown"], "the recipient dropdown")
        search = page.locator(sel["recipient_search"]).first
        searched = False
        try:
            search.wait_for(state="visible", timeout=5000)
            # The account number is the most specific search term. Set it in
            # one go: typing key by key re-filters the list on every keystroke.
            search.fill(request.destination_account)
            searched = True
        except PlaywrightTimeoutError:
            logger.debug("No recipient search box; scanning the full list.")
        try:
            recipient = self._find_recipient(request)
        except TransferError:
            if not searched:
                raise
            # The search may format accounts differently: retry on the full list.
            logger.info(
                "Recipient not found by account search; scanning the full list."
            )
            search.fill("")
            recipient = self._find_recipient(request)
        self._form_click(recipient, "the recipient")
        self._wait_for_selector(sel["selected_name"], timeout_override=15000)
        self._save_debug_info("transfer_02_recipient_selected")

        logger.info("Filling amount.")
        self._form_type(sel["amount_input"], str(int(request.amount)), "the amount")
        if request.message:
            self._form_type(sel["message_input"], request.message, "the message")
        self._wait_for_selector(sel["submit_enabled"], timeout_override=15000)
        self._save_debug_info("transfer_03_amount_filled")

    def _find_recipient(self, request: TransferRequest):
        """Returns the row of the recipient matching both RUT and account.

        Reads every visible row in one call and rescans until
        RECIPIENTS_TIMEOUT_MS, because contacts load (and filter after a
        search) a few seconds after the dropdown opens.
        """
        page = self._ensure_page()
        rows = page.locator(self.SELECTORS["recipient_rows"])
        deadline = time.monotonic() + self.RECIPIENTS_TIMEOUT_MS / 1000
        texts: list = []
        while True:
            try:
                texts = rows.all_inner_texts()
            except Exception:
                texts = []  # The list re-rendered while reading it; rescan.
            matches = [
                i
                for i, text in enumerate(texts)
                if self.recipient_text_matches(text, request)
            ]
            if len(matches) > 1:
                raise TransferError(
                    "More than one registered recipient matches; refusing to guess."
                )
            if matches:
                return rows.nth(matches[0])
            if time.monotonic() >= deadline:
                break
            page.wait_for_timeout(self.RECIPIENTS_POLL_MS)

        logger.info(f"Recipient not found among {len(texts)} visible contacts.")
        raise TransferError(
            f"Recipient {request.destination_rut} / "
            f"****{request.destination_account[-4:]} is not registered. "
            "Register it in Bice's website first."
        )

    _RUT_PATTERN = r"\d{1,2}\.?\d{3}\.?\d{3}-[\dkK]"

    @classmethod
    def recipient_text_matches(cls, text: str, request: TransferRequest) -> bool:
        """True if a recipient row shows the requested RUT and account (or its ending)."""
        ruts = {normalize_rut(m) for m in re.findall(cls._RUT_PATTERN, text)}
        if request.destination_rut not in ruts:
            return False
        # Drop RUTs so their digits are not mistaken for an account number.
        rest = re.sub(cls._RUT_PATTERN, " ", text)
        for group in re.findall(r"\d[\d\-\s]*\d", rest):
            digits = re.sub(r"\D", "", group)
            if len(digits) >= 4 and request.destination_account.endswith(digits):
                return True
        return False

    # ------------------------------------------------------------------

    def _read_confirmation_summary(self) -> TransferSummary:
        """Reads the filled form: selected recipient card, amount and origin."""
        page = self._ensure_page()
        sel = self.SELECTORS
        name = page.locator(sel["selected_name"]).first
        card = name.locator("xpath=ancestor::*[.//li][1]")
        rows = card.locator(sel["selected_rows"])
        texts = [rows.nth(i).inner_text() for i in range(rows.count())]
        pairs = self.pairs_from_rows(texts)
        if not pairs:
            raise DataExtractionError("Could not read the selected recipient.")

        pairs["Nombre"] = name.inner_text().strip()
        pairs["Monto"] = page.locator(sel["amount_input"]).input_value()
        origin = page.locator(sel["origin_account"])
        if origin.count():
            pairs["Cuenta origen"] = origin.first.inner_text().strip()
        return self.summary_from_pairs(pairs)

    @staticmethod
    def pairs_from_rows(texts) -> dict:
        """Turns rows like 'RUT: 12.345.678-5' into {'RUT': '12.345.678-5'}."""
        pairs = {}
        for text in texts:
            text = " ".join(text.split())
            if ":" not in text:
                continue
            label, value = text.split(":", 1)
            if label.strip() and value.strip():
                pairs[label.strip()] = value.strip()
        return pairs

    @classmethod
    def summary_from_pairs(cls, pairs: dict) -> TransferSummary:
        """Maps label/value pairs to a summary."""
        fields: dict = {}
        for label, value in pairs.items():
            low = label.lower()
            for field, keys in cls.SUMMARY_LABELS.items():
                if field not in fields and any(k in low for k in keys):
                    fields[field] = value
                    break

        amount = None
        if "amount" in fields:
            digits = re.sub(r"\D", "", fields["amount"])
            amount = Decimal(digits) if digits else None

        account = fields.get("destination_account")
        return TransferSummary(
            amount=amount,
            destination_rut=normalize_rut(fields.get("destination_rut")),
            destination_account=re.sub(r"\D", "", account) if account else None,
            destination_name=fields.get("destination_name"),
            destination_bank=fields.get("destination_bank"),
            origin_account=fields.get("origin_account"),
            raw_data=pairs,
        )

    # ------------------------------------------------------------------

    def _submit_transfer(self, second_factor: SecondFactorCallback) -> None:
        page = self._ensure_page()
        sel = self.SELECTORS
        logger.info("Clicking 'Autorizar con BICE Pass'.")
        self._click(sel["submit_enabled"])
        page.wait_for_timeout(2000)
        self._save_debug_info("transfer_04_second_factor")

        code_input = page.locator(sel["second_factor_code_input"])
        if code_input.count() and code_input.first.is_visible():
            code = second_factor(
                SecondFactorChallenge(
                    kind="code", message="Ingresa la clave de tu segundo factor."
                )
            )
            if not code:
                raise TransferError("No second-factor code provided.")
            self._fill(code_input, code, delay=80)
            self._click(sel["second_factor_code_submit"])
        else:
            second_factor(
                SecondFactorChallenge(
                    kind="app_approval",
                    message="Aprueba la transferencia en tu app BICE Pass.",
                )
            )

    def _read_receipt(self) -> Optional[str]:
        """Watches the page until BICE shows success or rejection.

        Saves a debug snapshot each time the visible text changes (digits
        ignored, so a countdown does not count as a change).
        """
        page = self._ensure_page()
        sel = self.SELECTORS
        deadline = time.monotonic() + self.SECOND_FACTOR_TIMEOUT_MS / 1000
        last_text = None
        snapshots = 0
        while True:
            if page.locator(sel["receipt_ready"]).count():
                try:  # Let the receipt finish rendering before it is captured.
                    page.wait_for_load_state("networkidle", timeout=5000)
                except PlaywrightTimeoutError:
                    pass
                self._save_debug_info("transfer_05_success")
                receipt = page.locator(sel["receipt_id"])
                if receipt.count():
                    match = re.search(r"(\d{4,})", receipt.first.inner_text())
                    if match:
                        return match.group(1)
                return None
            if page.locator(sel["declined"]).count():
                self._save_debug_info("transfer_05_declined")
                raise TransferDeclined(
                    "Bice shows the transfer was rejected. Nothing was sent."
                )

            try:
                text = re.sub(r"\d", "", page.locator("body").inner_text(timeout=2000))
            except PlaywrightTimeoutError:
                text = last_text
            if text != last_text and snapshots < self.MAX_WAITING_SNAPSHOTS:
                snapshots += 1
                self._save_debug_info(f"transfer_05_waiting_{snapshots:02d}")
                last_text = text

            if time.monotonic() >= deadline:
                raise DataExtractionError("No success or rejection screen appeared.")
            page.wait_for_timeout(1000)
