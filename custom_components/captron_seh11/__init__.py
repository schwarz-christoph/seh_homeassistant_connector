"""CAPTRON SEH11 integration for Home Assistant."""


async def async_setup_entry(hass, entry):
    from .runtime import Runtime

    entry.runtime_data = await Runtime.start(hass, entry)
    return True


async def async_unload_entry(hass, entry):
    await entry.runtime_data.stop()
    return True


async def async_remove_entry(hass, entry):
    from .runtime import remove_entry

    await remove_entry(hass, entry)
