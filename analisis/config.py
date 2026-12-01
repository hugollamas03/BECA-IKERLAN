import os
from pathlib import Path

ANALISIS = Path(__file__).resolve().parent
BASE = ANALISIS.parent                    # ...\DOCUMENTOS
RAW = BASE / "00 - Raw data"
SCHEDULERS = BASE / "schedulers"
CACHE = ANALISIS / "cache"

# --- Grupo de celdas con el que se trabaja ---
# Se elige con la variable de entorno TIPO_CELDAS (PowerShell:  $env:TIPO_CELDAS = "thermal"  y para volver
# a las continuas:  Remove-Item Env:TIPO_CELDAS). Todos los scripts cambian de grupo sin tocarlos, y las
# carpetas de salida cambian a figuras_thermal / informes_thermal para no pisar las de las continuas.
TIPO_CELDAS = os.environ.get("TIPO_CELDAS", "continuous")
TIPOS = {
    "continuous": {
        "patron": r"^C(\d+) - (\d\.\d) V standard cycling - continuous$",
        "recorte": "arbin",        # se muestran los ciclos hasta el ultimo con fila en StatisticsByCycle de Arbin
        "etiqueta": "ciclado continuo",
        "carpeta_por_celda": {},   # carpeta de ciclado distinta de PREFIJO_CARPETA_CICLADO para alguna celda
    },
    "thermal": {
        # tolera 'C17- 3.8 V' y 'C29  - 4.1 V' (espacios distintos antes del guion)
        "patron": r"^C(\d+)\s*-\s*(\d\.\d)\s*V thermal limited cycling$",
        "recorte": "incompleto",   # se omite el ciclo final del evento termico (sin descarga)
        "etiqueta": "ciclado thermal limited",
        "carpeta_por_celda": {},   # p. ej. {29: "06_", 30: "06_"}: ver nota sobre C29/C30
    },
}
if TIPO_CELDAS not in TIPOS:
    raise ValueError(f"TIPO_CELDAS = {TIPO_CELDAS!r} no valido; opciones: {list(TIPOS)}")

_SUFIJO = "" if TIPO_CELDAS == "continuous" else f"_{TIPO_CELDAS}"
FIGURAS = ANALISIS / f"figuras{_SUFIJO}"
INFORMES = ANALISIS / f"informes{_SUFIJO}"
FIG_CURVAS = FIGURAS / "curvas_carga"
FIG_COMPARATIVAS = FIGURAS / "comparativas"
FIG_DEGRADACION = FIGURAS / "degradacion"

PATRON_CARPETA_CELDA = TIPOS[TIPO_CELDAS]["patron"]
PREFIJO_CARPETA_CICLADO = "04_"

# Si cambia la lectura/normalizacion del loader, subir este numero: invalida la cache vieja.
CACHE_VERSION = 2

# --- Temperaturas (Aux 1 = ambiente, Aux 2 = celda) ---
# ΔT de cada fase (carga / descarga):
#   "ambiente"    -> max(T_celda - T_amb) dentro de la fase
#   "inicio_fase" -> max(T_celda) - T_celda en el primer punto de la fase
DELTA_T_REFERENCIA = "ambiente"
UMBRAL_CORRIENTE_A = 0.05      # |I| > umbral => carga (I>0) o descarga (I<0)

# --- Deteccion de incidencias en el canal ---
SALTO_TIEMPO_S = 1.0           # retroceso de Test_Time mayor que esto => 'retroceso'
PAUSA_FECHA_H = 1.0            # hueco de Date_Time mayor que esto => 'pausa larga'
TOL_CAPACIDAD_AH = 0.005       # diferencia canal vs Arbin que se considera discrepancia

# --- FEC ---
N_CICLOS_REF = 5               # C_nom de cada celda = media de Q_descarga de sus primeros N ciclos
CAP_NOMINAL_AH = 1.5           # capacidad nominal del fabricante

for _d in (CACHE, FIGURAS, INFORMES, FIG_CURVAS, FIG_COMPARATIVAS, FIG_DEGRADACION):
    _d.mkdir(exist_ok=True)
