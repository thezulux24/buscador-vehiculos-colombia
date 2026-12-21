# Buscador de vehículos Colombia

Herramienta personal para buscar anuncios de carros y motos en Colombia. Escribes un vehículo
(`"mazda 3 2018"`, `"toyota hilux 2015-2020"`, `"yamaha nmax"`) y devuelve una lista corta de
anuncios relevantes con precio, año, kilometraje, ciudad y el enlace al anuncio original.

Corre como un [Actor de Apify](https://docs.apify.com/platform/actors) bajo demanda: una búsqueda
por ejecución, iniciada manualmente.

## Qué hace

1. Interpreta la búsqueda: marca, modelo y año o rango de años (`"2015-2020"`).
2. **Marketplaces** (búsqueda en vivo): consulta el buscador de cada portal y descarga solo las
   páginas necesarias para reunir la cantidad pedida (50 por defecto).
3. **Concesionarios y vendedores de flota** (sin buscador propio): descarga su inventario público
   como máximo una vez cada 12 horas, lo guarda en caché y filtra localmente; la mayoría de las
   búsquedas no vuelve a consultarlos.
4. Descarta anuncios que no contienen todas las palabras buscadas ("mazda 3" no devuelve "mazda 323"),
   une, quita duplicados entre fuentes y entrega los resultados con el enlace al anuncio original.

## Fuentes

**Marketplaces**

| Fuente | Acceso |
|---|---|
| [Carroya](https://www.carroya.com) | API pública del buscador del sitio (marca/línea) |
| [Vendetunave](https://www.vendetunave.co) | Página pública de resultados de búsqueda |
| [Autocosmos](https://www.autocosmos.com.co) | Página pública de usados por marca/modelo |
| Mercado Libre / TuCarro | **En integración** mediante la API oficial de Mercado Libre (OAuth, solo lectura del endpoint de búsqueda) |

**Bancos, flotas y concesionarios** (inventario público del propio sitio, en caché)

| Fuente | Tipo |
|---|---|
| [Tu360Movilidad (Bancolombia)](https://movilidadtu360.bancolombia.com) | Marketplace bancario: particulares, concesionarios y motos nuevas |
| [Usados Renting Colombia](https://www.usadosrentingcolombia.com) | Vehículos de flota con historial |
| Autoland, Casatoro, Wcar, Vardi, Autonal, Usados Multimarca, Autoexpo, Carmax Colombia, Automax, Los Coches, Autoniza, Automarcali | Concesionarios / usados certificados |
| Motai, Digimotos, Tumotoenlaweb | Motos nuevas y usadas |

## Uso responsable

- **Solo lectura.** No publica, compra, contacta vendedores ni modifica nada en ninguna plataforma.
- **Bajo volumen.** Una búsqueda por ejecución, iniciada por una persona; pocas páginas por fuente y
  máximo 6 conexiones simultáneas por sitio.
- **Caché.** Repetir la misma búsqueda dentro de 6 horas responde desde caché, y los inventarios de
  concesionarios se descargan como máximo una vez cada 12 horas para todas las búsquedas.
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
| `cacheHours` | Vigencia de la caché de resultados |
| `inventoryCacheHours` | Vigencia de la caché de inventarios de concesionarios |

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
buscador/sources.py  Marketplaces con buscador; cada uno entrega resultados página por página
buscador/inventarios/  Inventarios de bancos, flotas, concesionarios y motos
buscador/registry.py Registro de todas las fuentes
src/main.py          Entrada del Actor: caché, reparto entre fuentes, filtros y salida
.actor/              Configuración del Actor y esquema de entrada
```
