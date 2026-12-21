# Buscador de vehículos Colombia

Herramienta personal para buscar anuncios de carros y motos en Colombia. Escribes un vehículo
(`"mazda 3 2018"`, `"toyota hilux 2015-2020"`, `"yamaha nmax"`) y devuelve una lista corta de
anuncios relevantes con precio, año, kilometraje, ciudad y el enlace al anuncio original.

Corre como un [Actor de Apify](https://docs.apify.com/platform/actors) bajo demanda: una búsqueda
por ejecución, iniciada manualmente.

## Qué hace

1. Interpreta la búsqueda: marca, modelo y año o rango de años (`"2015-2020"`).
2. Consulta el buscador de cada fuente y descarga solo las páginas necesarias para reunir la
   cantidad pedida (50 por defecto).
3. Descarta anuncios que no contienen todas las palabras buscadas ("mazda 3" no devuelve "mazda 323").
4. Une, quita duplicados entre portales y entrega los resultados con el enlace al anuncio original.

## Fuentes

| Fuente | Acceso |
|---|---|
| [Carroya](https://www.carroya.com) | API pública del buscador del sitio (marca/línea) |
| [Vendetunave](https://www.vendetunave.co) | Página pública de resultados de búsqueda |
| [Autocosmos](https://www.autocosmos.com.co) | Página pública de usados por marca/modelo |
| Mercado Libre / TuCarro | **En integración** mediante la API oficial de Mercado Libre (OAuth, solo lectura del endpoint de búsqueda) |

## Uso responsable

- **Solo lectura.** No publica, compra, contacta vendedores ni modifica nada en ninguna plataforma.
- **Bajo volumen.** Una búsqueda por ejecución, iniciada por una persona; pocas páginas por fuente y
  máximo 6 conexiones simultáneas por sitio.
- **Caché.** Repetir la misma búsqueda dentro de 6 horas responde desde caché, sin volver a consultar
  las fuentes.
- **Atribución.** Cada resultado indica su fuente y enlaza al anuncio original, donde se hace
  cualquier contacto o transacción.
- **Datos mínimos.** Solo se guardan datos del vehículo y del anuncio; no se recopilan teléfonos,
  correos ni datos personales de vendedores.
- **Credenciales fuera del código.** Las claves de API se configuran como variables secretas del
  entorno de ejecución y nunca se incluyen en el repositorio.

## Entrada

| Campo | Descripción |
|---|---|
| `query` | Vehículo a buscar, con año o rango opcional |
| `maxItems` | Cantidad de resultados (por defecto 50) |
| `vehicleType` | `auto`, `carro` o `moto` |
| `minYear` / `maxYear`, `minPrice` / `maxPrice`, `maxMileageKm` | Filtros opcionales |
| `cities`, `condition` | Ciudad/departamento y nuevo/usado |
| `sortBy` | Mezclado por fuente, precio, año o kilometraje |
| `sources` | Fuentes a consultar |
| `cacheHours` | Vigencia de la caché |

## Salida (por anuncio)

`title`, `brand`, `model`, `version`, `year`, `price`, `mileage_km`, `city`, `department`,
`transmission`, `fuel_type`, `condition`, `image`, `source_name`, `url`, `published_at`.

## Ejecución

```bash
pip install -r requirements.txt

# Local (input en storage/key_value_stores/default/INPUT.json)
python -m src

# En Apify
apify push
apify call <usuario>/buscador-vehiculos-colombia -i '{"query": "mazda 3 2018", "maxItems": 30}'
```

## Estructura

```text
buscador/core.py     Interpretación de la búsqueda, relevancia, formato de resultados y cliente HTTP
buscador/sources.py  Un adaptador por fuente; cada uno entrega resultados página por página
src/main.py          Entrada del Actor: caché, reparto entre fuentes, filtros y salida
.actor/              Configuración del Actor y esquema de entrada
```
