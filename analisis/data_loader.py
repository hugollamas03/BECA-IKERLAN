"""Lectura de los Excel de ciclado + cache en Parquet (celdas 'continuous' y 'thermal limited').

La cache guarda SOLO lo lento y determinista: hojas leidas, columnas normalizadas
y canales concatenados. Todo lo derivado (resumen por ciclo, FEC...) se calcula al
cargar (ciclos.py), asi que cambiar esos calculos no obliga a regenerar la cache.
Si cambia la lectura/normalizacion de aqui, subir CACHE_VERSION en config.py.

El grupo de celdas se elige con la variable de entorno TIPO_CELDAS (ver config.py).

Uso:
    python data_loader.py              -> procesa todas las celdas del grupo (usa cache si esta al dia)
    python data_loader.py --forzar     -> regenera la cache
    python data_loader.py --celda 23   -> solo una celda
"""
import argparse
import hashlib
import re
import time

import numpy as np
import pandas as pd

import config as cfg
from ciclos import (ciclos_corregidos, construir_resumen, informe_anomalias, recortar_incompleto,
                    recortar_resumen)

_avisados = set()


def _aviso(msg):
    """Imprime cada aviso una sola vez (buscar_celdas se llama en cada cargar_celda)."""
    if msg not in _avisados:
        _avisados.add(msg)
        print(msg)


# ----------------------------------------------------------------------------
# Localizacion de archivos
# ----------------------------------------------------------------------------
def _clave_natural(path):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", path.name)]


def _es_stats(f):
    return "statistic" in f.name.lower()


def buscar_celdas(tipo=None):
    """{num_celda: {'voltaje': float, 'canal': [xlsx...], 'stats': xlsx|None}} del grupo `tipo`."""
    tipo = tipo or cfg.TIPO_CELDAS
    conf = cfg.TIPOS[tipo]
    celdas = {}
    for carpeta in sorted(cfg.RAW.iterdir()):
        m = re.match(conf["patron"], carpeta.name, re.I)
        if not (carpeta.is_dir() and m):
            continue
        num = int(m.group(1))
        prefijo = conf["carpeta_por_celda"].get(num, cfg.PREFIJO_CARPETA_CICLADO)
        subs = [s for s in carpeta.iterdir() if s.is_dir() and s.name.startswith(prefijo)]
        if len(subs) != 1:
            _aviso(f"AVISO: C{num} ({carpeta.name!r}): {len(subs)} carpetas '{prefijo}*', se omite")
            continue
        xlsx = [f for f in subs[0].glob("*.xlsx") if not f.name.startswith("~$")]
        stats = [f for f in xlsx if _es_stats(f)]
        canal = [f for f in xlsx if not _es_stats(f)]
        corregidos = [f for f in canal if "corregido" in f.name.lower()]
        if corregidos:                                   # si hay version corregida, solo se usa esa
            descartados = [f.name for f in canal if f not in corregidos]
            _aviso(f"AVISO: C{num}: se usan solo los Excel 'corregido' ({len(corregidos)}); "
                   f"se descartan: {descartados}")
            canal = corregidos
        if not canal:
            _aviso(f"AVISO: C{num}: sin Excel de canal en {subs[0].name}, se omite")
            continue
        celdas[num] = {
            "voltaje": float(m.group(2)),
            "canal": sorted(canal, key=_clave_natural),
            "stats": stats[0] if stats else None,
        }
    return celdas


# ----------------------------------------------------------------------------
# Normalizacion
# ----------------------------------------------------------------------------
NOMBRE_TEMP = {"1": "T_amb", "2": "T_celda"}     # Aux 1 = ambiente, Aux 2 = celda


def _renombrar(c):
    c = str(c).strip()
    m = re.match(r"^Aux_Temperature\D*(\d)\D*$", c)     # equipo v7 y v8
    if m:
        return NOMBRE_TEMP[m.group(1)]
    m = re.match(r"^Aux_dT/dt\D*(\d)\D*$", c)
    if m:
        return f"d{NOMBRE_TEMP[m.group(1)]}_dt"
    if c.lower() == "discharge_time(s)":                # 'DisCharge_Time(s)' en v7
        return "Discharge_Time(s)"
    return c


def _normalizar(df):
    df = df.copy()
    df.columns = [_renombrar(c) for c in df.columns]
    if "Date_Time" in df.columns and not pd.api.types.is_datetime64_any_dtype(df["Date_Time"]):
        txt = df["Date_Time"].astype(str).str.replace(",", ".", regex=False).str.strip()
        df["Date_Time"] = pd.to_datetime(txt, format="%m/%d/%Y %H:%M:%S.%f", errors="coerce")
    return df.drop(columns=["Voltage(mV)", "Current(mA)"], errors="ignore")


def _hojas(xl):
    """(canal, ciclo, step): nombre de cada hoja o None si no existe (el 'Statistices' no tiene canal;
    algunas celdas no traen hojas de estadisticas)."""
    n = xl.sheet_names
    canal = next((s for s in n if re.match(r"^channel[-_]\d+_\d+$", s, re.I)), None)
    ciclo = next((s for s in n if s.lower().startswith("statisticsbycycle")), None)
    step = next((s for s in n if s.lower().startswith("statisticsbystep")), None)
    return canal, ciclo, step


def _vacia():
    return pd.DataFrame({"Cycle_Index": pd.Series(dtype="int64")})


def _parse_opcional(xl, hoja):
    """Hoja de estadisticas normalizada; vacia si no existe o no tiene columna Cycle_Index (no es utilizable)."""
    if hoja is None:
        return _vacia()
    df = _normalizar(xl.parse(hoja))
    return df if "Cycle_Index" in df.columns else _vacia()


# ----------------------------------------------------------------------------
# Lectura de una celda (lento) -> canal, resumen Arbin por ciclo, resumen Arbin por step
# ----------------------------------------------------------------------------
def _leer_excels(info):
    avisos = []
    canales, ciclos_por_archivo, steps_por_archivo = [], [], []
    for f in info["canal"]:
        t0 = time.time()
        xl = pd.ExcelFile(f, engine="calamine")
        h_canal, h_ciclo, h_step = _hojas(xl)
        if h_canal is None:
            raise ValueError(f"{f.name}: no tiene hoja de canal (hojas: {xl.sheet_names})")
        canales.append(_normalizar(xl.parse(h_canal)))
        ciclos_por_archivo.append(_parse_opcional(xl, h_ciclo))
        steps_por_archivo.append(_parse_opcional(xl, h_step))
        print(f"   leido {f.name} ({time.time() - t0:.0f} s)")

    # Hojas de estadisticas de referencia: la primera utilizable (primero el 'Statistices' si existe)
    fuentes = []
    if info["stats"] is not None:
        xl = pd.ExcelFile(info["stats"], engine="calamine")
        _, h_ciclo, h_step = _hojas(xl)
        fuentes.append((info["stats"].name, _parse_opcional(xl, h_ciclo), _parse_opcional(xl, h_step)))
    fuentes += [(f.name, c, s) for f, c, s in zip(info["canal"], ciclos_por_archivo, steps_por_archivo)]
    ciclo_ref, step_ref, origen = _vacia(), _vacia(), "ninguno"
    for nombre, c, s in fuentes:
        if ciclo_ref.empty and not c.empty:
            ciclo_ref, origen = c, nombre
        if step_ref.empty and not s.empty:
            step_ref = s
    if ciclo_ref.empty:
        avisos.append("sin StatisticsByCycle utilizable: no se puede comparar con Arbin (todo sale del canal)")

    # Las hojas de estadisticas de todos los archivos deben coincidir con la de referencia
    for f, c in zip(info["canal"], ciclos_por_archivo):
        if c.empty or ciclo_ref.empty:
            continue
        comunes = [k for k in ("Cycle_Index", "Charge_Capacity(Ah)", "Discharge_Capacity(Ah)")
                   if k in c and k in ciclo_ref]
        if c.shape[0] != ciclo_ref.shape[0] or not all(
                np.allclose(c[k], ciclo_ref[k], equal_nan=True) for k in comunes):
            avisos.append(f"StatisticsByCycle de {f.name} NO coincide con la de referencia ({origen})")

    canal = pd.concat(canales, ignore_index=True)
    if "Date_Time" in canal and canal["Date_Time"].isna().any():
        avisos.append(f"{int(canal['Date_Time'].isna().sum())} fechas no interpretadas (NaT)")
    return canal, ciclo_ref, step_ref, avisos


def cargar_celda(num, forzar=False, verbose=True, tipo=None):
    tipo = tipo or cfg.TIPO_CELDAS
    celdas = buscar_celdas(tipo)
    if num not in celdas:
        raise KeyError(f"Celda {num} no encontrada en el grupo '{tipo}'. Disponibles: {sorted(celdas)}")
    info = celdas[num]
    v = cfg.CACHE_VERSION
    fuentes = info["canal"] + ([info["stats"]] if info["stats"] else [])
    if tipo == "continuous":
        pref = f"C{num}"                       # las continuas conservan sus nombres de cache
    else:                                      # en las demas, el nombre incluye una marca de los archivos de origen:
        marca = hashlib.md5("|".join(f.name for f in fuentes).encode()).hexdigest()[:6]
        pref = f"C{num}_{tipo}_{marca}"        # cambiar de carpeta o de 'corregido' invalida la cache sola
    rutas = {k: cfg.CACHE / f"{pref}_{k}_v{v}.parquet" for k in ("canal", "arbin_ciclo", "arbin_step")}
    mtime_src = max(f.stat().st_mtime for f in fuentes)

    if not forzar and all(r.exists() and r.stat().st_mtime >= mtime_src for r in rutas.values()):
        if verbose:
            print(f"C{num}: cache al dia")
        tablas = {k: pd.read_parquet(r) for k, r in rutas.items()}
    else:
        print(f"C{num}: leyendo {len(info['canal'])} Excel de canal ...")
        canal, ciclo, step, avisos = _leer_excels(info)
        tablas = {"canal": canal, "arbin_ciclo": ciclo, "arbin_step": step}
        for k, df in tablas.items():
            df.to_parquet(rutas[k], index=False)
        for a in avisos:
            print(f"   AVISO C{num}: {a}")

    # --- Derivados (rapidos, no se cachean) ---
    r_full = construir_resumen(tablas["canal"])
    anom = informe_anomalias(r_full, tablas["arbin_ciclo"])
    anom.to_csv(cfg.INFORMES / f"C{num}_anomalias.csv", sep=";", decimal=",", index=False, encoding="utf-8-sig")
    if cfg.TIPOS[tipo]["recorte"] == "arbin" and not tablas["arbin_ciclo"].empty:
        resumen, omitidos = recortar_resumen(r_full, tablas["arbin_ciclo"])
    else:
        resumen, omitidos = recortar_incompleto(r_full)
    return {**tablas, "resumen": resumen, "resumen_completo": r_full, "omitidos": omitidos, "anomalias": anom,
            "voltaje": info["voltaje"], "num": num, "tipo": tipo}


def imprimir_resumen(d):
    r, a = d["resumen"], d["anomalias"]
    print(f"   C{d['num']} ({d['voltaje']} V): {len(r)} ciclos mostrados, filas de canal {d['canal'].shape[0]}")
    if d["omitidos"]:
        print(f"   ciclos finales omitidos (fin del ensayo / evento termico): {d['omitidos']}")
    fix = [k for k in ciclos_corregidos(a) if k not in d["omitidos"]]
    if fix:
        print(f"   ciclos cuyo dato Arbin faltaba o era erroneo (ahora desde canal): {fix}")
    for motivo, n in a["motivo"].value_counts().items():
        print(f"      - {motivo}: {n}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--celda", type=int, nargs="*", help="numeros de celda (por defecto todas)")
    ap.add_argument("--forzar", action="store_true", help="regenera la cache")
    a = ap.parse_args()
    todas = buscar_celdas()
    print(f"Grupo '{cfg.TIPO_CELDAS}'. Celdas encontradas: {sorted(todas)}")
    for n in (a.celda or sorted(todas)):
        imprimir_resumen(cargar_celda(n, forzar=a.forzar))
    print(f"\nInformes de anomalias en: {cfg.INFORMES}")
