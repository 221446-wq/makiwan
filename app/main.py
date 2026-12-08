"""Makiwan – backend FastAPI.

Recibe la foto y los datos del artesano, llama a un modelo de IA multimodal
(Gemini), calcula el precio con una regla propia y devuelve la ficha
trilingüe, el precio y los posts. Registra cada ficha en SQLite para las métricas.
"""
import asyncio
import base64
import json
import os
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.staticfiles import StaticFiles

BASE = Path(__file__).resolve().parent
load_dotenv(BASE.parent / ".env")

PROVIDER = os.getenv("PROVIDER", "gemini").strip().lower()
GEMINI_KEY = os.getenv("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash").strip()
# Modelos de respaldo separados por comas (se usan si el principal está saturado)
GEMINI_FALLBACK = [m.strip() for m in os.getenv("GEMINI_FALLBACK", "gemini-3.8-flash,gemini-3.5-flash-lite").split(",")]
DB = Path(os.getenv("DB_PATH", str(BASE.parent / "makiwan.db")))

TIPOS_IMAGEN = {"image/jpeg", "image/png", "image/webp"}
MAX_BYTES = 5 * 1024 * 1024
FACTOR_MIN, FACTOR_MAX, RANGO = 0.8, 1.6, 0.15

app = FastAPI(title="Makiwan", version="1.0")


# ---------- base de datos (métricas) ----------
def db():
    con = sqlite3.connect(DB)
    con.execute(
        """CREATE TABLE IF NOT EXISTS fichas (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            fecha TEXT, tipo TEXT, proveedor TEXT,
            segundos REAL, factor REAL, precio INTEGER)"""
    )
    return con


# ---------- prompt ----------
def armar_prompt(tipo: str, material: str, horas: float, autor: str) -> str:
    return f"""Eres el asistente de Makiwan, que ayuda a artesanos de Cusco (Perú) a vender sus productos en línea.
Mira la foto del producto adjunta y usa estos datos que dio el artesano:
- Tipo de producto: {tipo}
- Material principal: {material or 'no indicado'}
- Horas de trabajo: {horas or 'no indicado'}
- Artesano y comunidad: {autor or 'no indicado'}

Reglas:
- No inventes materiales, técnicas, historia ni comunidad que no estén en la foto o en los datos. Si algo no se ve claro, dilo en "advertencias".
- Tono respetuoso: el artesano es el autor; evita estereotipos "exóticos".
- Quechua: usa quechua sureño (Cusco-Collao), frases simples. Si no estás seguro de algún término, agrégalo a "advertencias".
- Descripciones de máximo 70 palabras cada una.
- "factor_precio": número entre 0.8 y 1.6 que ajusta un precio base (materiales + horas × valor de la hora) según el detalle, la complejidad y el valor que percibiría un turista. 1 = sin ajuste.

Responde SOLO con un objeto JSON con esta forma exacta:
{{"nombre":{{"es":"","en":"","qu":""}},"descripcion":{{"es":"","en":"","qu":""}},"factor_precio":1.0,"razon_precio":"(en español, 1-2 frases)","posts":{{"instagram":"(español e inglés, con hashtags)","facebook":"(español)","tiktok":"(corto, con hashtags)"}},"advertencias":["..."]}}"""


def extraer_json(texto: str) -> dict:
    t = texto.strip()
    if t.startswith("```"):
        t = t.strip("`")
        t = t[t.find("{"):]
    ini, fin = t.find("{"), t.rfind("}")
    if ini < 0 or fin < 0:
        raise ValueError("La IA no devolvió JSON")
    return json.loads(t[ini:fin + 1])


# ---------- proveedores de IA ----------
async def llamar_gemini(prompt: str, img: bytes, mime: str) -> dict:
    if not GEMINI_KEY:
        raise HTTPException(500, "Falta GEMINI_API_KEY en el archivo .env")
    body = {
        "contents": [{"parts": [
            {"inline_data": {"mime_type": mime, "data": base64.b64encode(img).decode()}},
            {"text": prompt},
        ]}],
        "generationConfig": {"responseMimeType": "application/json", "temperature": 0.6},
    }
    # Si el modelo está saturado (503) o hay límite de uso (429), reintenta
    # con espera creciente y, si sigue fallando, prueba el modelo de respaldo.
    modelos = [GEMINI_MODEL] + [m for m in GEMINI_FALLBACK if m and m != GEMINI_MODEL]
    r = None
    async with httpx.AsyncClient(timeout=90) as c:
        for modelo in modelos:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{modelo}:generateContent"
            for espera in (0, 2, 5):
                if espera:
                    await asyncio.sleep(espera)
                r = await c.post(url, params={"key": GEMINI_KEY}, json=body)
                if r.status_code not in (429, 500, 503):
                    break
            if r.status_code == 200:
                break
    if r.status_code in (429, 503):
        raise HTTPException(503, "La IA está muy ocupada en este momento. Espera un minuto y vuelve a intentarlo.")
    if r.status_code != 200:
        raise HTTPException(502, f"Error de Gemini ({r.status_code}): {r.text[:300]}")
    data = r.json()
    partes = data.get("candidates", [{}])[0].get("content", {}).get("parts", [])
    return extraer_json("".join(p.get("text", "") for p in partes))


DEMO = {
    "nombre": {"es": "Producto artesanal de Cusco", "en": "Handcrafted product from Cusco",
               "qu": "Qusqumanta makiwan ruwasqa"},
    "descripcion": {
        "es": "Modo demo: este texto es fijo y no lo generó la IA. Configura PROVIDER=gemini en el archivo .env para generar fichas reales a partir de la foto.",
        "en": "Demo mode: this text is fixed and was not generated by AI.",
        "qu": "(Modo demo)",
    },
    "factor_precio": 1.0,
    "razon_precio": "Modo demo: sin ajuste de la IA.",
    "posts": {"instagram": "Modo demo #Cusco #HechoAMano", "facebook": "Modo demo",
              "tiktok": "Modo demo #Cusco"},
    "advertencias": ["Modo demo: resultado fijo, sin IA."],
}


# ---------- API ----------
@app.post("/api/generar")
async def generar(
    foto: UploadFile = File(...),
    tipo: str = Form("Otro"),
    material: str = Form(""),
    horas: float = Form(0),
    costo: float = Form(0),
    tarifa: float = Form(10),
    autor: str = Form(""),
):
    mime = (foto.content_type or "").lower()
    if mime not in TIPOS_IMAGEN:
        raise HTTPException(400, "La foto debe ser JPG, PNG o WEBP.")
    img = await foto.read()
    if len(img) > MAX_BYTES:
        raise HTTPException(400, "La foto pesa más de 5 MB.")

    t0 = time.perf_counter()
    prompt = armar_prompt(tipo, material.strip(), max(horas, 0), autor.strip())
    try:
        if PROVIDER == "demo":
            ficha = DEMO
        else:
            ficha = await llamar_gemini(prompt, img, mime)
    except HTTPException:
        raise
    except (ValueError, json.JSONDecodeError, IndexError, KeyError, AttributeError):
        raise HTTPException(502, "La respuesta de la IA llegó incompleta. Intenta otra vez.")
    except httpx.HTTPError:
        raise HTTPException(502, "No se pudo conectar con la IA. Revisa tu internet.")
    segundos = round(time.perf_counter() - t0, 1)

    # Regla de precio: base propia; la IA solo ajusta con un factor acotado.
    horas, costo, tarifa = max(horas, 0), max(costo, 0), max(tarifa, 0)
    base = costo + horas * tarifa
    try:
        factor = float(ficha.get("factor_precio", 1))
    except (TypeError, ValueError):
        factor = 1.0
    factor = min(FACTOR_MAX, max(FACTOR_MIN, factor))
    sugerido = round(base * factor)
    precio = {"base": round(base), "factor": factor, "sugerido": sugerido,
              "minimo": round(sugerido * (1 - RANGO)), "maximo": round(sugerido * (1 + RANGO)),
              "costo": costo, "horas": horas, "tarifa": tarifa}

    try:
        with db() as con:
            con.execute("INSERT INTO fichas (fecha, tipo, proveedor, segundos, factor, precio) VALUES (?,?,?,?,?,?)",
                        (datetime.now(timezone.utc).isoformat(), tipo, PROVIDER, segundos, factor, sugerido))
    except sqlite3.Error:
        pass  # si el servidor no deja guardar, la ficha igual se entrega

    return {"ficha": ficha, "precio": precio, "segundos": segundos, "proveedor": PROVIDER}


@app.get("/api/metricas")
def metricas():
    try:
        with db() as con:
            n, prom = con.execute("SELECT COUNT(*), AVG(segundos) FROM fichas").fetchone()
    except sqlite3.Error:
        n, prom = 0, 0
    return {"fichas": n, "segundos_promedio": round(prom or 0, 1), "proveedor": PROVIDER}


@app.get("/api/salud")
def salud():
    return {"ok": True, "proveedor": PROVIDER}


app.mount("/", StaticFiles(directory=BASE / "static", html=True), name="static")
