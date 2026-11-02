# Documentación API Compra Ágil (v2 Beta)

> **Validado con muestra real**: `tests/fixtures/compra_agil_sample.json`.

## 1. Conexión y Autenticación
* **Base URL**: `https://api2.mercadopublico.cl`
* **Autenticación obligatoria**: Header HTTP `ticket: <MP_TICKET>`
  * *Nota*: Usa el mismo `MP_TICKET` de `.env` enviado en la cabecera `ticket`.
  * Cabeceras recomendadas:
    * `ticket: <MP_TICKET>`
    * `Accept: application/json`

## 2. Endpoints
* **Listado**: `GET /v2/compra-agil`
* **Detalle**: `GET /v2/compra-agil/{codigo}` (ej. `2074-55-COT26`)
* **URL de ficha: decisión**:
  * Hallazgo verificado por el usuario: la ficha pública de una Compra Ágil exige iniciar sesión con ClaveÚnica en Mercado Público. La candidata A (`DetailsAcquisition.aspx?idlicitacion=<COT>`) da "No pertenece a la unidad de la ficha" y pide sesión; la candidata B (`BuscarLicitacion.aspx`) da 404. No existe un enlace público directo y estable sin sesión.
  * Diseño decidido para T9: cada Compra Ágil se muestra con su código, un botón "Copiar código" y un enlace general al buscador de Compra Ágil, configurable en `config.yaml` como `compra_agil.search_url` (vacío por defecto). Si `search_url` está vacío, la UI muestra solo el código y el botón. Nota en pantalla: "El detalle requiere iniciar sesión en Mercado Público".

## 3. Parámetros de Consulta (Query Params en Listado)
* `tamano_pagina`: Entero (ej. 15, 50).
* `numero_pagina`: Entero (1, 2, ...).
* `estado`: Filtro por estado (ej. `publicada`).
* `region`: Entero código de región (ej. `13`).
* `q`: Búsqueda de texto/palabras clave en título/descripción (mutuamente excluyente con `id`).
* `publicado_desde` / `publicado_hasta`: Filtro temporal ISO 8601.

## 4. Estructura Real de la Respuesta (`success: "OK"`)
Respuesta envoltorio:
```json
{
  "success": "OK",
  "trace": null,
  "errors": null,
  "payload": {
    "items": [...],
    "paginacion": {
      "total_paginas": 667,
      "numero_pagina": 1,
      "tamano_pagina": 15,
      "total_resultados": 10000
    }
  }
}
```

### Estructura de cada elemento en `payload.items`:
Campos reales confirmados:
* `codigo` (string): Identificador único (ej. `"2074-55-COT26"`).
* `nombre` (string): Título o descripción del requerimiento de cotización.
* `estado` (object):
  * `id_estado` (int): ej. `2`
  * `codigo` (string): ej. `"publicada"`
  * `glosa` (string): ej. `"Publicada"`
* `convocatoria` (object):
  * `estado_convocatoria` (int): ej. `1`
  * `descripcion` (string): ej. `"Primer llamado"`
* `fechas` (object):
  * `fecha_publicacion` (string): ej. `"2026-10-29 19:56"` (formato `YYYY-MM-DD HH:MM`, zona **UTC** sin marcador — ver T9d)
  * `fecha_cierre` (string): ej. `"2026-11-03 11:00"` (formato `YYYY-MM-DD HH:MM`, zona **UTC** sin marcador — ver T9d)
  * `fecha_ultimo_cambio` (string): ej. `"2026-10-29T20:00:00.757Z"`
  * `fecha_cierre_primer_llamado` (string): ej. `"2026-11-03T11:00:00Z"`
  * `fecha_cierre_segundo_llamado` (string|null): ej. `"2026-11-08T02:03:25.183Z"`
* `montos` (object):
  * `moneda` (string): `"CLP"`
  * `monto_disponible` (number): ej. `260000`
  * `monto_disponible_clp` (number): ej. `260000`
* `institucion` (object):
  * `organismo_comprador` (string)
  * `rut` (string)
  * `unidad_compra` (string)
  * `region` (int)
  * `nombre_region` (string)
* `resumen` (object):
  * `total_ofertas_recibidas` (int)
* `links` (object):
  * `detalle` (string): ej. `"/v2/compra-agil/2074-55-COT26"`

## 5. Zona Horaria de `fecha_cierre` (T9d)

**Deducción**: En el fixture, registro `2074-55-COT26`:
- `fechas.fecha_cierre`: `"2026-11-03 11:00"` (sin TZ)
- `fechas.fecha_cierre_primer_llamado`: `"2026-11-03T11:00:00Z"` (UTC explícito)

Los valores son idénticos en hora y fecha → `fecha_cierre` está almacenado en **UTC** sin marcador. Verificado en 3 registros adicionales del fixture (coincidencia exacta en todos).

**Conversión**: parsear como `datetime` con `tzinfo=UTC`, luego `.astimezone(ZoneInfo("America/Santiago"))` para display.
Chile en horario de verano (octubre): UTC-3, en horario de invierno: UTC-4. La biblioteca `zoneinfo` gestiona esto automáticamente.

**Nota de incertidumbre**: Si la API cambia la semántica en el futuro, podría haber un desfase. Siempre comparar con `fecha_cierre_primer_llamado` al depurar.

## 6. Diferencias clave con Licitaciones v1
1. **Ruta y Wrapper**: Los ítems están en `payload.items` (en v1 estaban en `Listado`).
2. **Campos anidados**: `fechas.fecha_cierre` y `estado.codigo` en vez de campos planos en raíz.
3. **Formato de fecha de cierre**: Viene `"YYYY-MM-DD HH:MM"` en `fechas.fecha_cierre` (o con `T` y `Z` en `fecha_cierre_primer_llamado`).
4. **Paginación**: Explícita en `payload.paginacion` con `total_paginas` y `total_resultados`.
