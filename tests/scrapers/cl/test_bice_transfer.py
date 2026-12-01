"""Tests for the parsing helpers of the Banco Bice transfer flow."""

from decimal import Decimal

import pytest

from fintself.core.models import TransferRequest
from fintself.scrapers.cl.bice_transfer import BiceTransferScraper


@pytest.fixture
def request_() -> TransferRequest:
    return TransferRequest(
        destination_rut="12.345.678-5",
        destination_account="000123456789",
        amount=15000,
    )


class TestRecipientTextMatches:
    def test_full_account(self, request_):
        text = "Juan Pérez\n12.345.678-5\nBanco Estado · Cuenta RUT 000123456789"
        assert BiceTransferScraper.recipient_text_matches(text, request_)

    def test_masked_account(self, request_):
        text = "Juan Pérez 12.345.678-5 Cuenta Corriente ****6789"
        assert BiceTransferScraper.recipient_text_matches(text, request_)

    def test_wrong_account(self, request_):
        text = "Juan Pérez 12.345.678-5 Cuenta Corriente ****1111"
        assert not BiceTransferScraper.recipient_text_matches(text, request_)

    def test_wrong_rut(self, request_):
        text = "Ana Soto 11.111.111-1 Cuenta Corriente ****6789"
        assert not BiceTransferScraper.recipient_text_matches(text, request_)

    def test_rut_digits_are_not_taken_as_account(self):
        # Account ends in 6785, same as the last digits of the RUT body + DV.
        req = TransferRequest(
            destination_rut="12.345.678-5", destination_account="9996785", amount=1
        )
        text = "Juan Pérez 12.345.678-5 Cuenta ****1111"
        assert not BiceTransferScraper.recipient_text_matches(text, req)


class TestSummaryFromPairs:
    def test_maps_labels(self):
        summary = BiceTransferScraper.summary_from_pairs(
            {
                "Monto a transferir": "$ 15.000",
                "Nombre destinatario": "Juan Pérez",
                "RUT": "12.345.678-5",
                "Banco": "Banco Estado",
                "Cuenta destino": "Cuenta RUT ****6789",
                "Cuenta origen": "Cuenta Corriente 01-23456-7",
            }
        )
        assert summary.amount == Decimal("15000")
        assert summary.destination_rut == "12345678-5"
        assert summary.destination_account == "6789"
        assert summary.destination_name == "Juan Pérez"
        assert summary.destination_bank == "Banco Estado"

    def test_missing_amount_is_none(self):
        summary = BiceTransferScraper.summary_from_pairs({"RUT": "12.345.678-5"})
        assert summary.amount is None


class TestPairsFromRows:
    def test_selected_recipient_card(self):
        # Row texts as Bice renders the selected-recipient card.
        pairs = BiceTransferScraper.pairs_from_rows(
            [
                "RUT: 12.345.678-5",
                "Banco:\nItau Chile",
                "Tipo de cuenta: Cuenta corriente",
                "Número de cuenta: 000123456789",
                "Email: correo@ejemplo.cl",
                "sin etiqueta",
            ]
        )
        assert pairs["RUT"] == "12.345.678-5"
        assert pairs["Banco"] == "Itau Chile"
        assert "sin etiqueta" not in pairs.values()

        pairs.update({"Nombre": "Comunidad Edificio", "Monto": "123"})
        summary = BiceTransferScraper.summary_from_pairs(pairs)
        assert summary.amount == Decimal("123")
        assert summary.destination_rut == "12345678-5"
        assert summary.destination_account == "000123456789"
        assert summary.destination_bank == "Itau Chile"
        assert summary.destination_name == "Comunidad Edificio"

    def test_recipient_list_row(self):
        # Text of an li.li-filter row in the recipient dropdown.
        text = (
            "Comunidad Edificio\nRUT:\n12.345.678-5\nBanco:\nItau Chile\n"
            "Tipo de cuenta:\nCuenta corriente\nNúmero de cuenta:\n000123456789"
        )
        req = TransferRequest(
            destination_rut="12.345.678-5",
            destination_account="000123456789",
            amount=123,
        )
        assert BiceTransferScraper.recipient_text_matches(text, req)
        other = req.model_copy(update={"destination_account": "000123450000"})
        assert not BiceTransferScraper.recipient_text_matches(text, other)


class TestFindRecipient:
    def _scraper(self, filas_por_intento):
        from unittest.mock import MagicMock

        scraper = BiceTransferScraper(debug_mode=False)
        scraper.RECIPIENTS_TIMEOUT_MS = 300
        scraper.RECIPIENTS_POLL_MS = 1
        scraper.page = MagicMock()
        rows = scraper.page.locator.return_value
        rows.all_inner_texts.side_effect = (
            list(filas_por_intento) + [filas_por_intento[-1]] * 1000
        )
        return scraper, rows

    def _fila(self, rut, cuenta):
        return f"Contacto\nRUT:\n{rut}\nNúmero de cuenta:\n{cuenta}"

    def test_lee_la_lista_en_una_llamada_y_espera_que_cargue(self, request_):
        objetivo = self._fila("12.345.678-5", "000123456789")
        scraper, rows = self._scraper(
            [[], [self._fila("11.111.111-1", "1234"), objetivo]]
        )
        scraper._find_recipient(request_)
        rows.nth.assert_called_once_with(1)
        assert rows.all_inner_texts.call_count == 2

    def test_dos_coincidencias_no_adivina(self, request_):
        from fintself.core.exceptions import TransferError

        objetivo = self._fila("12.345.678-5", "000123456789")
        scraper, _ = self._scraper([[objetivo, objetivo]])
        with pytest.raises(TransferError, match="refusing to guess"):
            scraper._find_recipient(request_)

    def test_no_registrado(self, request_):
        from fintself.core.exceptions import TransferError

        scraper, _ = self._scraper([[self._fila("11.111.111-1", "1234")]])
        with pytest.raises(TransferError, match="not registered"):
            scraper._find_recipient(request_)
