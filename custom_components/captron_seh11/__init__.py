"""CAPTRON SEH11 integration for Home Assistant."""


async def async_setup_entry(hass, entry):
    from .runtime import PLATFORMS, Runtime

    entry.runtime_data = runtime = await Runtime.start(hass, entry)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    await runtime.connect()
    return True


async def async_unload_entry(hass, entry):
    from .runtime import PLATFORMS

    if not await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        return False
    await entry.runtime_data.stop()
    return True


async def async_remove_entry(hass, entry):
    from .runtime import state_path

    await hass.async_add_executor_job(lambda: state_path(hass, entry).unlink(missing_ok=True))
