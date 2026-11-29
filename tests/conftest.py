"""Shared pytest fixtures."""
from unittest.mock import patch

import pytest

from custom_components.eos_energiezentrale.energy import plugin_diagnostics


@pytest.fixture
def immediate_notices():
    """Show a brief device failure at once, to inspect the details it retains."""
    with patch.object(plugin_diagnostics, 'DEVICE_READ_GRACE_S', 0):
        yield
