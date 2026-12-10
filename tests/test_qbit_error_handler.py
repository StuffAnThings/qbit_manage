"""Unit tests for modules/qbit_error_handler.py — exception classification."""

from __future__ import annotations

from unittest.mock import MagicMock
from unittest.mock import patch

import pytest
from qbittorrentapi import APIConnectionError
from qbittorrentapi import Conflict409Error
from qbittorrentapi import Forbidden403Error
from qbittorrentapi import HTTPError
from qbittorrentapi import InternalServerError500Error
from qbittorrentapi import InvalidRequest400Error
from qbittorrentapi import LoginFailed
from qbittorrentapi import NotFound404Error
from qbittorrentapi import Unauthorized401Error
from qbittorrentapi import UnsupportedMediaType415Error

from modules.qbit_error_handler import QbitAPIErrorHandler


@pytest.mark.parametrize(
    ("error_class", "title"),
    [
        (APIConnectionError, "Connection Error"),
        (LoginFailed, "Authentication Error"),
        (Forbidden403Error, "API Error"),
        (NotFound404Error, "API Warning"),
        (Conflict409Error, "API Warning"),
        (InvalidRequest400Error, "Request Error"),
        (Unauthorized401Error, "Authentication Error"),
        (UnsupportedMediaType415Error, "Media Error"),
        (InternalServerError500Error, "Server Error"),
        (HTTPError, "HTTP Error"),
    ],
)
@patch("modules.qbit_error_handler.logger")
def test_error_is_reported_under_its_own_category(_mock_logger, error_class, title):
    """HTTP errors subclass APIConnectionError, so they must be matched before it."""
    config = MagicMock()

    handled = QbitAPIErrorHandler(config).handle_api_error(error_class("boom"), "step")

    assert handled is True
    config.notify.assert_called_once()
    assert config.notify.call_args.args[1] == title
