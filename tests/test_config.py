"""Tests de T1 Config — sin red, sin reloj real."""

import os

import pytest

from mapache.config import AppConfig, ConfigError, Perfil, load_config, load_dotenv

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

VALID_YAML = """\
max_per_run: 3
include:
  - desarrollo web
  - consultoria ti
exclude:
  - insumos computacionales
"""

VALID_ENV = {
    "MP_TICKET": "ticket-de-prueba",
    "TELEGRAM_TOKEN": "123:ABC",
    "TELEGRAM_CHAT_ID": "-1001234567890",
}


# ---------------------------------------------------------------------------
# Config válida
# ---------------------------------------------------------------------------


def test_config_valida(tmp_path, monkeypatch):
    """load_config retorna AppConfig completo cuando YAML y env son correctos."""
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(VALID_YAML, encoding="utf-8")

    for k, v in VALID_ENV.items():
        monkeypatch.setenv(k, v)

    cfg = load_config(cfg_file, require_secrets=True)

    assert isinstance(cfg, AppConfig)
    assert cfg.max_per_run == 3
    assert "desarrollo web" in cfg.include
    assert "insumos computacionales" in cfg.exclude
    assert cfg.mp_ticket == "ticket-de-prueba"
    assert cfg.telegram_token == "123:ABC"
    assert cfg.telegram_chat_id == "-1001234567890"


# ---------------------------------------------------------------------------
# Secretos ausentes con require_secrets=True
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("missing_var", list(VALID_ENV.keys()))
def test_config_secreto_ausente_falla(tmp_path, monkeypatch, missing_var):
    """Falta cualquier variable de entorno → ConfigError con nombre de la var."""
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(VALID_YAML, encoding="utf-8")

    for k, v in VALID_ENV.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv(missing_var)

    with pytest.raises(ConfigError) as exc_info:
        load_config(cfg_file, require_secrets=True)

    assert missing_var in str(exc_info.value)


# ---------------------------------------------------------------------------
# Secretos ausentes con require_secrets=False (--dry-run --fixture)
# ---------------------------------------------------------------------------


def test_config_dry_run_sin_secretos(tmp_path, monkeypatch):
    """require_secrets=False permite secretos vacíos (modo --dry-run --fixture)."""
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(VALID_YAML, encoding="utf-8")

    monkeypatch.delenv("MP_TICKET", raising=False)
    monkeypatch.delenv("TELEGRAM_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)

    cfg = load_config(cfg_file, require_secrets=False)

    assert cfg.mp_ticket == ""
    assert cfg.telegram_token == ""
    assert cfg.telegram_chat_id == ""


# ---------------------------------------------------------------------------
# YAML ausente o malformado
# ---------------------------------------------------------------------------


def test_config_yaml_ausente(tmp_path, monkeypatch):
    """YAML inexistente → ConfigError con ruta."""
    ruta = tmp_path / "no_existe.yaml"
    for k, v in VALID_ENV.items():
        monkeypatch.setenv(k, v)

    with pytest.raises(ConfigError) as exc_info:
        load_config(ruta, require_secrets=True)

    assert "no_existe.yaml" in str(exc_info.value)


def test_config_yaml_campo_faltante(tmp_path, monkeypatch):
    """YAML sin 'include' → ConfigError indicando el campo."""
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text("max_per_run: 3\nexclude: []\n", encoding="utf-8")

    for k, v in VALID_ENV.items():
        monkeypatch.setenv(k, v)

    with pytest.raises(ConfigError) as exc_info:
        load_config(cfg_file, require_secrets=True)

    assert "include" in str(exc_info.value)


# ---------------------------------------------------------------------------
# Carga de .env (parser propio)
# ---------------------------------------------------------------------------


def test_dotenv_carga_correcta(tmp_path, monkeypatch):
    """load_dotenv carga variables clave=valor en os.environ."""
    env_file = tmp_path / ".env"
    env_file.write_text("VAR_A=alfa\nVAR_B=beta\n", encoding="utf-8")

    monkeypatch.delenv("VAR_A", raising=False)
    monkeypatch.delenv("VAR_B", raising=False)

    load_dotenv(env_file)

    assert os.environ.get("VAR_A") == "alfa"
    assert os.environ.get("VAR_B") == "beta"


def test_dotenv_comentarios_y_lineas_vacias(tmp_path, monkeypatch):
    """load_dotenv ignora comentarios con # y líneas vacías o de sólo espacios."""
    env_file = tmp_path / ".env"
    env_file.write_text(
        "# Comentario al inicio\n"
        "\n"
        "   # Comentario con espacios antes\n"
        "VAR_VALIDA=valor_ok\n"
        "   \n"
        "# Otro comentario final\n",
        encoding="utf-8",
    )

    monkeypatch.delenv("VAR_VALIDA", raising=False)

    load_dotenv(env_file)

    assert os.environ.get("VAR_VALIDA") == "valor_ok"


def test_dotenv_comillas_y_espacios(tmp_path, monkeypatch):
    """load_dotenv elimina comillas simples/dobles y espacios alrededor del valor."""
    env_file = tmp_path / ".env"
    env_file.write_text(
        'VAR_DOBLE="valor con espacios y dobles comillas"\n'
        "VAR_SIMPLE='valor simple'\n"
        "VAR_ESPACIOS =  valor_sin_comillas  \n"
        'VAR_VACIA_DOBLE=""\n'
        "VAR_VACIA_SIMPLE=''\n"
        "VAR_IGUAL_EN_VALOR=clave=con=iguales\n",
        encoding="utf-8",
    )

    for k in (
        "VAR_DOBLE",
        "VAR_SIMPLE",
        "VAR_ESPACIOS",
        "VAR_VACIA_DOBLE",
        "VAR_VACIA_SIMPLE",
        "VAR_IGUAL_EN_VALOR",
    ):
        monkeypatch.delenv(k, raising=False)

    load_dotenv(env_file)

    assert os.environ.get("VAR_DOBLE") == "valor con espacios y dobles comillas"
    assert os.environ.get("VAR_SIMPLE") == "valor simple"
    assert os.environ.get("VAR_ESPACIOS") == "valor_sin_comillas"
    assert os.environ.get("VAR_VACIA_DOBLE") == ""
    assert os.environ.get("VAR_VACIA_SIMPLE") == ""
    assert os.environ.get("VAR_IGUAL_EN_VALOR") == "clave=con=iguales"


def test_dotenv_prioridad_entorno_sobre_dotenv(tmp_path, monkeypatch):
    """Variables ya definidas en el entorno tienen prioridad y NO se sobrescriben."""
    env_file = tmp_path / ".env"
    env_file.write_text(
        "VAR_PRIORIDAD=desde_dotenv\nVAR_NUEVA=desde_dotenv\n",
        encoding="utf-8",
    )

    monkeypatch.setenv("VAR_PRIORIDAD", "desde_entorno")
    monkeypatch.delenv("VAR_NUEVA", raising=False)

    load_dotenv(env_file)

    assert os.environ.get("VAR_PRIORIDAD") == "desde_entorno"
    assert os.environ.get("VAR_NUEVA") == "desde_dotenv"


def test_dotenv_ausencia_sin_error(tmp_path):
    """Si el archivo .env no existe, load_dotenv no lanza error."""
    ruta_inexistente = tmp_path / ".env_que_no_existe"
    load_dotenv(ruta_inexistente)


def test_config_carga_secretos_desde_dotenv(tmp_path, monkeypatch):
    """load_config obtiene secretos desde .env si no están previamente en el entorno."""
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(VALID_YAML, encoding="utf-8")

    env_file = tmp_path / ".env"
    env_file.write_text(
        "MP_TICKET=ticket-desde-dotenv\n"
        'TELEGRAM_TOKEN="token-desde-dotenv"\n'
        "TELEGRAM_CHAT_ID='-100999888'\n",
        encoding="utf-8",
    )

    for k in VALID_ENV:
        monkeypatch.delenv(k, raising=False)

    cfg = load_config(cfg_file, require_secrets=True)

    assert cfg.mp_ticket == "ticket-desde-dotenv"
    assert cfg.telegram_token == "token-desde-dotenv"
    assert cfg.telegram_chat_id == "-100999888"


# ---------------------------------------------------------------------------
# Perfiles por rubro (E1)
# ---------------------------------------------------------------------------


def _perfiles(tmp_path, extra=""):
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text(VALID_YAML + extra, encoding="utf-8")
    return load_config(cfg_file, require_secrets=False).perfiles


def test_perfil_principal_sale_de_las_listas_raiz(tmp_path):
    """Un config.yaml sin perfiles sigue valiendo: solo existe el principal."""
    extra = "compra_agil:\n  include: [sitio web]\n  exclude: [toner]\n"
    assert _perfiles(tmp_path, extra) == [
        Perfil(
            nombre="Principal",
            include=["desarrollo web", "consultoria ti"],
            exclude=["insumos computacionales"],
            ca_include=["sitio web"],
            ca_exclude=["toner"],
        )
    ]


def test_perfiles_adicionales_van_despues_del_principal(tmp_path):
    extra = """\
nombre_perfil: Informática
perfiles:
  - nombre: Aseo
    include: [servicio de aseo]
  - nombre: Obras
    include: [construccion]
    exclude: [insumos]
    compra_agil:
      include: [reparacion]
      exclude: [vehiculo]
"""
    principal, aseo, obras = _perfiles(tmp_path, extra)
    assert principal.nombre == "Informática"
    # Sin compra_agil propio, usa las mismas listas en ambas fuentes.
    assert aseo == Perfil("Aseo", ["servicio de aseo"], [], ["servicio de aseo"], [])
    assert obras == Perfil(
        "Obras", ["construccion"], ["insumos"], ["reparacion"], ["vehiculo"]
    )


@pytest.mark.parametrize(
    ("extra", "mensaje"),
    [
        ("perfiles: aseo\n", "perfiles"),
        ("perfiles:\n  - include: [aseo]\n", "nombre"),
        ("perfiles:\n  - nombre: Aseo\n", "include"),
        ("perfiles:\n  - {nombre: Aseo, include: aseo}\n", "include"),
        ("perfiles:\n  - {nombre: Aseo, include: [1]}\n", "include"),
        (
            "perfiles:\n  - {nombre: Aseo, include: [a], compra_agil: x}\n",
            "compra_agil",
        ),
        ("perfiles:\n  - {nombre: Principal, include: [aseo]}\n", "repetido"),
    ],
)
def test_perfil_invalido_falla_con_mensaje_claro(tmp_path, extra, mensaje):
    with pytest.raises(ConfigError, match=mensaje):
        _perfiles(tmp_path, extra)
