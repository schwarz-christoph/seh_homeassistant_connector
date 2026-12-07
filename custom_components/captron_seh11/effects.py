"""SMC ring effects and orientations shared by MQTT and Modbus."""

RING_EFFECTS = {
    "Dauerlicht": ("SOLID_RING", 0),
    "Blinken": ("FLASH_RING", 1),
    "Bestätigung": ("CONFIRM", 2),
    "Umlaufender Punkt": ("POINT_ANIMATED_CLOCK", 84),
    "Umlaufender Ring": ("CIRCLE_ANIMATED_CLOCK", 85),
}

for label, token, register in (
    ("Pfeil", "SOLID_ARROW", 86),
    ("Blinkpfeil", "FLASH_ARROW", 90),
    ("Animierter Pfeil", "ANIMATED_ARROW", 94),
):
    for index, (direction, suffix) in enumerate(
        (
            ("nach oben", "UP"),
            ("nach unten", "DOWN"),
            ("nach links", "LEFT"),
            ("nach rechts", "RIGHT"),
        )
    ):
        RING_EFFECTS[f"{label} {direction}"] = (f"{token}_{suffix}", register + index)

for label, token, register in (("Pfeil", "SOLID_ARROW", 102), ("Blinkpfeil", "FLASH_ARROW", 106)):
    for index, (direction, suffix) in enumerate(
        (
            ("links oben", "UP_LEFT"),
            ("rechts oben", "UP_RIGHT"),
            ("links unten", "DOWN_LEFT"),
            ("rechts unten", "DOWN_RIGHT"),
        )
    ):
        RING_EFFECTS[f"{label} {direction}"] = (f"{token}_{suffix}", register + index)

ROTATIONS = {
    "0° (Normal)": ("BUTTON_ROTATION_NORMAL", 0),
    "180° (Kopfstehend)": ("BUTTON_ROTATION_UPSIDEDOWN", 1),
}
