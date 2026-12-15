"""Tests de T3 Matcher — sin red, sin reloj real.

Cubre: aciertos, exclusiones, no-coincidencias, tildes/mayúsculas,
y falsos positivos típicos de coincidencia parcial de palabra.
"""

import pytest

from mapache.matcher import coincidencia, matches, normalize

# ---------------------------------------------------------------------------
# Listas de keywords del config.yaml real
# ---------------------------------------------------------------------------

INCLUDE = [
    "desarrollo web",
    "desarrollo de software",
    "desarrollo de sistema",
    "sistema informatico",
    "plataforma web",
    "aplicacion web",
    "aplicacion movil",
    "sitio web",
    "pagina web",
    "consultoria ti",
    "consultoria informatica",
    "software a medida",
    "integracion de sistemas",
]

EXCLUDE = [
    "mantencion de vehiculos",
    "licencias de software",
    "insumos computacionales",
]


# ---------------------------------------------------------------------------
# normalize()
# ---------------------------------------------------------------------------


def test_normalize_minusculas() -> None:
    """Convierte a minúsculas."""
    assert normalize("HOLA Mundo") == "hola mundo"


def test_normalize_tildes() -> None:
    """Elimina tildes (vocales acentuadas)."""
    assert normalize("Integración Informática") == "integracion informatica"


def test_normalize_puntuacion() -> None:
    """Reemplaza puntuación por espacio y colapsa espacios."""
    assert normalize("desarrollo, web; y TI.") == "desarrollo web y ti"


def test_normalize_mezclado() -> None:
    """Combina mayúsculas, tildes y puntuación."""
    assert normalize("CONSULTORÍA TI (2026)") == "consultoria ti 2026"


# ---------------------------------------------------------------------------
# matches() — casos parametrizados
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("nombre", "expected", "desc"),
    [
        # --- Aciertos (True) ---
        (
            "Desarrollo de plataforma web para gestión municipal",
            True,
            "include 'plataforma web' — tilde en 'gestión' no interfiere",
        ),
        (
            "CONSULTORÍA TI para modernización de sistemas",
            True,
            "include 'consultoria ti' — mayúsculas y tilde",
        ),
        (
            "Desarrollo de Software a Medida para el Servicio",
            True,
            "include 'software a medida' — mayúsculas mixtas",
        ),
        (
            "Integración de Sistemas Legados",
            True,
            "include 'integracion de sistemas' — tildes múltiples",
        ),
        (
            "Consultoría Informática para organismos públicos",
            True,
            "include 'consultoria informatica' — tildes y mayúsculas",
        ),
        (
            "DESARROLLO WEB Y APLICACIONES MÓVILES",
            True,
            "include 'desarrollo web' — todo en mayúsculas",
        ),
        (
            "Sistema Informático de Gestión Tributaria",
            True,
            "include 'sistema informatico' — tilde en 'Informático'",
        ),
        # --- Excluidos por exclude (False) ---
        (
            "Mantención de Vehículos Institucionales",
            False,
            "exclude 'mantencion de vehiculos'",
        ),
        (
            "Adquisición de Licencias de Software de Oficina",
            False,
            "exclude 'licencias de software' — aunque 'software' aparece en include",
        ),
        (
            "Insumos Computacionales para oficina",
            False,
            "exclude 'insumos computacionales'",
        ),
        (
            "Provisión de Licencias de Software a Medida para Gestión",
            False,
            "include 'software a medida' coincide, "
            "pero exclude 'licencias de software' gana",
        ),
        # --- Sin coincidencia de include (False por no-match) ---
        (
            "Compra de equipos médicos hospitalarios",
            False,
            "ninguna frase de include coincide",
        ),
        (
            "Suministro de materiales de construcción",
            False,
            "ninguna frase de include coincide",
        ),
        # --- Falsos positivos: límite de palabra (False) ---
        (
            "Plataforma Webinar de Capacitación Docente",
            False,
            "falso positivo: 'web' dentro de 'webinar' NO activa 'plataforma web'",
        ),
        (
            "Capacitación mediante Webinars institucionales",
            False,
            "falso positivo: 'webinars' NO activa 'desarrollo web' ni 'plataforma web'",
        ),
        (
            "Desarrollo de Webinars para capacitación remota",
            False,
            "falso positivo: 'Desarrollo de Webinars' NO es "
            "'desarrollo de software' ni 'desarrollo web'",
        ),
        (
            "Sistema de Información para Webinar Educativo",
            False,
            "falso positivo: 'Sistema' + 'Webinar' no "
            "completan ninguna frase de include",
        ),
    ],
)
def test_matches(nombre: str, expected: bool, desc: str) -> None:
    """Verifica el resultado de matches() para una variedad de casos."""
    resultado = matches(nombre, INCLUDE, EXCLUDE)
    assert resultado == expected, (
        f"[{desc}] matches({nombre!r}) = {resultado}, esperado {expected}"
    )


# ---------------------------------------------------------------------------
# Edge cases adicionales
# ---------------------------------------------------------------------------


def test_matches_lista_include_vacia() -> None:
    """Sin frases de include → siempre False."""
    assert matches("Desarrollo de plataforma web", [], EXCLUDE) is False


def test_matches_lista_exclude_vacia() -> None:
    """Sin frases de exclude → solo depende de include."""
    assert matches("Desarrollo de plataforma web", INCLUDE, []) is True


def test_matches_texto_vacio() -> None:
    """Texto vacío → False (no coincide con ningún include)."""
    assert matches("", INCLUDE, EXCLUDE) is False


def test_matches_frase_include_con_tildes_en_config() -> None:
    """Las frases del config también se normalizan correctamente."""
    include_con_tildes = ["Desarrollo Web"]  # keyword con mayúscula
    assert matches("Contratación de Desarrollo Web", include_con_tildes, []) is True


def test_matches_web_no_coincide_con_webservice() -> None:
    """'web' como parte de 'webservice' (sin espacio) no activa include."""
    # Después de normalizar, 'webservice' sigue siendo una sola palabra
    assert matches("Plataforma Webservice API REST", INCLUDE, []) is False


def test_matches_software_en_exclude_no_es_substring() -> None:
    """'licencias de software' excluye solo cuando la frase completa está presente."""
    # El texto tiene 'software' pero no la frase 'licencias de software'
    assert matches("Desarrollo de Software para Municipio", INCLUDE, EXCLUDE) is True


# ---------------------------------------------------------------------------
# Plural: s / es opcional por palabra
# ---------------------------------------------------------------------------


def test_plural_sistemas_informaticos_coincide_con_keyword_singular() -> None:
    """'sistemas informáticos' (plural) debe coincidir con 'sistema informatico'."""
    assert matches("Sistemas Informáticos de Gestión Municipal", INCLUDE, []) is True


def test_plural_webinars_no_activa_keyword_web() -> None:
    """'webinars' NO debe coincidir con la keyword aislada 'web'."""
    include_web = ["web"]  # hipotético: keyword de una sola palabra
    assert matches("Webinars institucionales", include_web, []) is False


def test_plural_consultorias_ti() -> None:
    """'consultorías TI' (plural con tilde) coincide con 'consultoria ti'."""
    assert matches("Consultorías TI para municipalidades", INCLUDE, []) is True


def test_plural_integraciones_de_sistemas() -> None:
    """'integraciones de sistemas' coincide con 'integracion de sistemas'."""
    assert matches("Integraciones de Sistemas para ERP Municipal", INCLUDE, []) is True


def test_plural_desarrollo_de_softwares_no_activa_exclude() -> None:
    """Plural en include no rompe la lógica de exclude."""
    # "licencias de software" en exclude bloquea aunque
    # "softwares a medida" (plural) matchee include
    assert (
        matches(
            "Licencias de Softwares a Medida para Gestión",
            INCLUDE,
            EXCLUDE,
        )
        is False
    )


def test_plural_es_integraciones() -> None:
    """Plural con sufijo 'es': 'integraciones' coincide con 'integracion'.

    La keyword 'integracion de sistemas' tiene 'integracion' en singular.
    El texto 'Integraciones de Sistemas' debe coincidir porque:
    - 'integracion' + 'es' = 'integraciones'  ✓
    - 'sistemas' ya es plural base del keyword, coincide directamente  ✓
    """
    assert matches("Integraciones de Sistemas para ERP", INCLUDE, []) is True


def test_plural_no_activa_palabra_distinta() -> None:
    """El plural de 'web' ('webs') no debe activar 'webinar' ni viceversa."""
    include_web = ["web"]
    # 'webs' sí debe coincidir con keyword 'web'
    assert matches("Portales Webs Institucionales", include_web, []) is True
    # 'webinars' NO debe coincidir con keyword 'web'
    assert matches("Plataforma de Webinars Educativos", include_web, []) is False


def test_plurales_especificacion_tarea2() -> None:
    """Verifica explícitamente los 4 casos de plurales de la tarea 2."""
    assert matches("sistemas informáticos", ["sistema informatico"], []) is True
    assert matches("aplicaciones web", ["aplicacion web"], []) is True
    assert matches("webinars", ["web"], []) is False
    assert matches("Webinar", ["web"], []) is False


def test_coincidencia_devuelve_la_primera_frase_que_coincide() -> None:
    """Dice por qué apareció: la frase tal como está en la configuración."""
    nombre = "Desarrollo de Sistemas Informáticos y sitio web"
    assert coincidencia(nombre, ["app", "sistema informático", "web"], []) == (
        "sistema informático"
    )


def test_coincidencia_none_si_no_hay_include_o_hay_exclude() -> None:
    assert coincidencia("Compra de resmas", ["web"], []) is None
    assert coincidencia("Curso webinar web", ["web"], ["curso"]) is None
