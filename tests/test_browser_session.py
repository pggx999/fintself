"""Tests for BaseScraper's session_factory hook."""

from contextlib import contextmanager
from unittest.mock import MagicMock, patch

import pytest

from fintself import get_scraper
from fintself.core.exceptions import LoginError
from fintself.scrapers.base import BaseScraper


class DummyScraper(BaseScraper):
    def __init__(self, *args, fail_login=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.fail_login = fail_login

    def _get_bank_id(self) -> str:
        return "dummy"

    def _login(self) -> None:
        if self.fail_login:
            raise LoginError("bad password")
        self.page.goto("https://example.test")

    def _scrape_movements(self):
        return []


def make_factory(page, events):
    @contextmanager
    def factory():
        events.append("open")
        try:
            yield page
        finally:
            events.append("close")

    return factory


def test_uses_factory_page_and_never_launches_own_browser():
    page, events = MagicMock(), []
    scraper = DummyScraper(debug_mode=False, session_factory=make_factory(page, events))
    with patch("fintself.scrapers.base.sync_playwright") as launch:
        assert scraper.scrape("u", "p") == []
    launch.assert_not_called()
    page.goto.assert_called_once_with("https://example.test")
    assert events == ["open", "close"]


def test_factory_session_is_closed_on_error():
    page, events = MagicMock(), []
    scraper = DummyScraper(
        debug_mode=False, fail_login=True, session_factory=make_factory(page, events)
    )
    with pytest.raises(LoginError):
        scraper.scrape("u", "p")
    assert events == ["open", "close"]


def test_get_scraper_passes_session_factory():
    factory = make_factory(MagicMock(), [])
    scraper = get_scraper("cl_bice", debug_mode=False, session_factory=factory)
    assert scraper.session_factory is factory


class TestBiceLoginWithExternalSession:
    def _scraper(self, form_visible: bool):
        from fintself.scrapers.cl.bice import BiceScraper

        scraper = BiceScraper(debug_mode=False)
        scraper.user, scraper.password = "12345678-5", "secret"
        scraper.page = MagicMock()
        scraper.page.locator.return_value.first.is_visible.return_value = form_visible
        scraper._open_login_form = MagicMock()
        scraper._wait_for_selector = MagicMock()
        scraper._type = MagicMock()
        scraper._click = MagicMock()
        return scraper

    def test_skips_navigation_when_form_is_open(self):
        scraper = self._scraper(form_visible=True)
        scraper._login()
        scraper._open_login_form.assert_not_called()
        scraper._type.assert_any_call("#username", "12345678-5", delay=100)

    def test_navigates_when_form_is_not_open(self):
        scraper = self._scraper(form_visible=False)
        scraper._login()
        scraper._open_login_form.assert_called_once()
