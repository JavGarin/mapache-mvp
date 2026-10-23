"""Test trivial de scaffold — verifica que el paquete es importable (T0)."""

import mapache


def test_package_importable() -> None:
    """El paquete mapache debe ser importable sin errores."""
    assert mapache.__name__ == "mapache"
