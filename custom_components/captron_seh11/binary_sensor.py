"""CAPTRON SEH11 entity platform."""

from .entities import setup_platform

async_setup_entry = setup_platform("binary_sensor")
