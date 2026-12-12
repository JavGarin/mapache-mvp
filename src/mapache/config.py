"""Carga de configuración: YAML (keywords) + variables de entorno (secretos).

Uso típico::

    cfg = load_config()                        # producción
    cfg = load_config(require_secrets=False)   # --dry-run --fixture
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

import yaml

# Ruta por defecto: config.yaml y .env en la raíz del proyecto
_DEFAULT_CONFIG = Path(__file__).parent.parent.parent / "config.yaml"
_DEFAULT_ENV = Path(__file__).parent.parent.parent / ".env"

# Variables de entorno obligatorias en producción
_REQUIRED_SECRETS = ("MP_TICKET", "TELEGRAM_TOKEN", "TELEGRAM_CHAT_ID")


class ConfigError(Exception):
    """Error de configuración con mensaje legible para el operador."""


@dataclass(frozen=True)
class CompraAgilConfig:
    """Configuración de la fuente Compra Ágil."""

    search_url: str
    max_pages: int
    include: list[str]
    exclude: list[str]


@dataclass(frozen=True)
class Perfil:
    """Rubro con sus palabras clave para cada fuente."""

    nombre: str
    include: list[str]
    exclude: list[str]
    ca_include: list[str]
    ca_exclude: list[str]


@dataclass(frozen=True)
class AppConfig:
    """Configuración completa de la aplicación."""

    max_per_run: int
    include: list[str]
    exclude: list[str]
    mp_ticket: str
    telegram_token: str
    telegram_chat_id: str
    compra_agil: CompraAgilConfig
    # El primero es el principal (listas raíz), el único que usa Telegram.
    perfiles: list[Perfil] = field(default_factory=list)


def load_dotenv(env_path: Path = _DEFAULT_ENV) -> None:
    """Carga variables desde un archivo .env si existe.

    Ignora líneas vacías y comentarios con #, divide en el primer '=',
    y quita espacios y comillas simples o dobles alrededor del valor.
    Las variables ya definidas en el entorno tienen prioridad y no se sobrescriben.
    Nunca imprime ni loguea valores.
    """
    if not env_path.is_file():
        return

    with env_path.open(encoding="utf-8-sig") as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if "=" not in line:
                continue
            key, val = line.split("=", 1)
            key = key.strip()
            val = val.strip()
            if len(val) >= 2 and (
                (val.startswith('"') and val.endswith('"'))
                or (val.startswith("'") and val.endswith("'"))
            ):
                val = val[1:-1]
            if key and key not in os.environ:
                os.environ[key] = val


def load_config(
    config_path: Path = _DEFAULT_CONFIG,
    require_secrets: bool = True,
    env_path: Path | None = None,
) -> AppConfig:
    """Carga y valida la configuración desde YAML y variables de entorno.

    Args:
        config_path: Ruta al archivo config.yaml.
        require_secrets: Si es True, lanza ConfigError cuando faltan
            MP_TICKET, TELEGRAM_TOKEN o TELEGRAM_CHAT_ID.
            Pasa False en modo --dry-run --fixture.
        env_path: Ruta alternativa al archivo .env. Si es None, busca .env
            en el directorio de config_path (o en la raíz del proyecto).

    Returns:
        AppConfig con todos los campos validados.

    Raises:
        ConfigError: Si el YAML no existe, falta un campo requerido,
            o falta una variable de entorno (con require_secrets=True).
    """
    raw = _load_yaml(config_path)
    target_env = env_path if env_path is not None else (config_path.parent / ".env")
    load_dotenv(target_env)
    secrets = _load_secrets(require_secrets)
    ca_raw = raw.get("compra_agil", {})
    compra_agil_cfg = CompraAgilConfig(
        search_url=ca_raw.get("search_url", ""),
        max_pages=int(ca_raw.get("max_pages", 10)),
        include=ca_raw.get("include", []),
        exclude=ca_raw.get("exclude", []),
    )
    return AppConfig(
        max_per_run=raw["max_per_run"],
        include=raw["include"],
        exclude=raw["exclude"],
        mp_ticket=secrets["MP_TICKET"],
        telegram_token=secrets["TELEGRAM_TOKEN"],
        telegram_chat_id=secrets["TELEGRAM_CHAT_ID"],
        compra_agil=compra_agil_cfg,
        perfiles=_load_perfiles(raw, compra_agil_cfg),
    )


# ---------------------------------------------------------------------------
# Helpers privados
# ---------------------------------------------------------------------------


def _load_yaml(path: Path) -> dict:
    """Lee y valida el YAML de keywords."""
    if not path.exists():
        raise ConfigError(f"Archivo de configuración no encontrado: {path}")

    try:
        with path.open(encoding="utf-8") as fh:
            data = yaml.safe_load(fh) or {}
    except yaml.YAMLError as exc:
        raise ConfigError(f"Error al parsear {path}: {exc}") from exc

    for campo in ("max_per_run", "include", "exclude"):
        if campo not in data:
            raise ConfigError(
                f"Campo '{campo}' ausente en {path}. "
                "Revisa config.yaml del repositorio."
            )

    return data


def _load_perfiles(raw: dict, ca: CompraAgilConfig) -> list[Perfil]:
    """Perfil principal (listas raíz) seguido de los de ``perfiles``."""
    principal = Perfil(
        nombre=str(raw.get("nombre_perfil") or "Principal"),
        include=raw["include"],
        exclude=raw["exclude"],
        ca_include=ca.include,
        ca_exclude=ca.exclude,
    )
    adicionales = raw.get("perfiles") or []
    if not isinstance(adicionales, list):
        raise ConfigError("'perfiles' debe ser una lista en config.yaml.")

    perfiles = [principal]
    for datos in adicionales:
        perfil = _parse_perfil(datos)
        if perfil.nombre in {p.nombre for p in perfiles}:
            raise ConfigError(f"Perfil repetido en config.yaml: '{perfil.nombre}'.")
        perfiles.append(perfil)
    return perfiles


def _parse_perfil(datos: object) -> Perfil:
    """Valida un perfil; sin ``compra_agil`` usa las mismas listas en ambas fuentes."""
    nombre = datos.get("nombre") if isinstance(datos, dict) else None
    if not isinstance(nombre, str) or not nombre.strip():
        raise ConfigError("Cada perfil de config.yaml necesita un 'nombre'.")
    ca = datos.get("compra_agil") or {}
    if not isinstance(ca, dict):
        raise ConfigError(
            f"Perfil '{nombre}': 'compra_agil' debe tener 'include' y 'exclude'."
        )

    include = _frases(datos, "include", nombre)
    exclude = _frases(datos, "exclude", nombre)
    if not include:
        raise ConfigError(f"Perfil '{nombre}': 'include' no puede estar vacío.")
    return Perfil(
        nombre=nombre.strip(),
        include=include,
        exclude=exclude,
        ca_include=_frases(ca, "include", nombre) if "include" in ca else include,
        ca_exclude=_frases(ca, "exclude", nombre) if "exclude" in ca else exclude,
    )


def _frases(datos: dict, campo: str, nombre: str) -> list[str]:
    """Lista de frases de un campo opcional; un texto suelto es un error."""
    valor = datos.get(campo) or []
    if not isinstance(valor, list) or not all(isinstance(f, str) for f in valor):
        raise ConfigError(f"Perfil '{nombre}': '{campo}' debe ser una lista de textos.")
    return valor


def _load_secrets(require_secrets: bool) -> dict[str, str]:
    """Lee las variables de entorno de secretos."""
    secrets: dict[str, str] = {}
    missing: list[str] = []

    for var in _REQUIRED_SECRETS:
        value = os.environ.get(var, "")
        if require_secrets and not value:
            missing.append(var)
        secrets[var] = value

    if missing:
        raise ConfigError(
            f"Variable(s) de entorno requerida(s) no definida(s): "
            f"{', '.join(missing)}. "
            "Define estas variables en .env (no en el código)."
        )

    return secrets
