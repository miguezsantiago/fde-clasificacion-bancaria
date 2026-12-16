"""Motor LLM base · PE2.

Recibe un movimiento bancario (`Entrada`), se lo pasa a Claude con un prompt de
plantilla, valida la respuesta contra `Salida` y devuelve el resultado junto con
lo que costó (tokens y USD) y lo que tardó (ms).

Si la respuesta no valida: registra qué campo falló, reintenta una vez con esa
información y, si vuelve a fallar, devuelve un `ErrorMotor` estructurado.
Los errores de la API (límite de uso, sin conexión, clave inválida) también
terminan en un `ErrorMotor`, nunca en una excepción suelta.

Uso:
    python src/motor.py                      # corre las 5 consultas de data/consultas_pe2.json
    python src/motor.py --consulta 4         # corre solo la consulta 4
    python src/motor.py --consulta 1 --simular salida-invalida
    python src/motor.py --consulta 1 --simular sin-conexion
"""

from __future__ import annotations

import argparse
import csv
import json
import logging
import os
import sys
import time
from datetime import datetime
from enum import Enum
from pathlib import Path
from string import Template
from typing import Optional, Union

import anthropic
from dotenv import load_dotenv
from pydantic import BaseModel, ValidationError

sys.path.insert(0, str(Path(__file__).resolve().parent))
from contrato import Entrada, Salida  # noqa: E402

RAIZ = Path(__file__).resolve().parent.parent
PROMPTS = Path(__file__).resolve().parent / "prompts"
load_dotenv(RAIZ / ".env")

MODELO = os.getenv("MODELO") or "claude-opus-5-5"  # vacío en .env = valor por defecto
ESFUERZO = os.getenv("ESFUERZO") or "low"  # clasificación corta: low alcanza
MAX_TOKENS = 4096
MAX_INTENTOS = 2  # el primero + un reintento

# Precios publicados por Anthropic, USD por millón de tokens (consultados en dic-2026).
PRECIOS_USD_POR_MTOK = {
    "claude-opus-5-5": {"entrada": 4.00, "salida": 20.00},
    "claude-sonnet-5-5": {"entrada": 2.00, "salida": 10.00},
    "claude-haiku-5-5": {"entrada": 0.10, "salida": 0.50},
}

log = logging.getLogger("motor")


# --------------------------------------------------------------------------- tipos de resultado


class TipoError(str, Enum):
    VALIDACION = "VALIDACION"
    API_LIMITE_DE_USO = "API_LIMITE_DE_USO"
    API_SIN_CONEXION = "API_SIN_CONEXION"
    API_AUTENTICACION = "API_AUTENTICACION"
    API_SIN_CREDITO = "API_SIN_CREDITO"
    API_RECHAZO = "API_RECHAZO"
    API_OTRO = "API_OTRO"


class CampoFallido(BaseModel):
    campo: str
    problema: str
    valor_recibido: Optional[str] = None


class Medicion(BaseModel):
    modelo: str
    intentos: int = 0
    tokens_entrada: int = 0
    tokens_salida: int = 0
    costo_usd: float = 0.0
    latencia_ms: int = 0


class ErrorMotor(BaseModel):
    ok: bool = False
    tipo: TipoError
    id_movimiento: str
    mensaje: str
    campos_fallidos: list[CampoFallido] = []
    accion: str = "El movimiento queda como REQUIERE_REVISION para una persona."


class Resultado(BaseModel):
    ok: bool = True
    salida: Salida


class Respuesta(BaseModel):
    resultado: Union[Resultado, ErrorMotor]
    medicion: Medicion


# --------------------------------------------------------------------------- prompt


def cargar_plantilla(nombre: str) -> Template:
    return Template((PROMPTS / nombre).read_text(encoding="utf-8"))


SISTEMA = (PROMPTS / "sistema.txt").read_text(encoding="utf-8")
PLANTILLA_USUARIO = cargar_plantilla("usuario.txt")


def armar_mensaje(entrada: Entrada, nota_reintento: str = "") -> str:
    """Completa la plantilla. El CUIT nunca sale hacia el proveedor del modelo."""
    return PLANTILLA_USUARIO.substitute(
        id_movimiento=entrada.id_movimiento,
        fecha=entrada.fecha.isoformat(),
        descripcion_banco=entrada.descripcion_banco,
        codigo_transaccion_banco=entrada.codigo_transaccion_banco or "(no informado)",
        monto=f"{entrada.monto:.2f}",
        moneda=entrada.moneda.value,
        cuit_contraparte="informado por el banco (oculto)" if entrada.cuit_contraparte else "no informado",
        nota_reintento=nota_reintento,
    )


def nota_de_reintento(texto_anterior: str, fallas: list[CampoFallido]) -> str:
    detalle = "\n".join(f"  - {f.campo}: {f.problema}" for f in fallas)
    return (
        "\nATENCIÓN: un intento anterior devolvió esta respuesta y no pasó la validación.\n"
        f"Respuesta anterior: {texto_anterior[:500]}\n"
        f"Campos que fallaron:\n{detalle}\n"
        "Devolvé el JSON corregido."
    )


# --------------------------------------------------------------------------- validación


def extraer_json(texto: str) -> dict:
    t = texto.strip()
    if t.startswith("```"):
        t = t.strip("`")
        t = t[t.find("{"):]
    inicio, fin = t.find("{"), t.rfind("}")
    if inicio == -1 or fin == -1:
        raise ValueError("la respuesta no contiene un objeto JSON")
    return json.loads(t[inicio : fin + 1])


def validar(texto: str, entrada: Entrada) -> tuple[Optional[Salida], list[CampoFallido]]:
    try:
        datos = extraer_json(texto)
    except (ValueError, json.JSONDecodeError) as e:
        return None, [CampoFallido(campo="(respuesta completa)", problema=f"no es JSON válido: {e}", valor_recibido=texto[:120])]
    try:
        return Salida.model_validate(datos, context={"entrada": entrada}), []
    except ValidationError as e:
        fallas = []
        for err in e.errors():
            campo = ".".join(str(p) for p in err["loc"]) or "(objeto)"
            fallas.append(
                CampoFallido(
                    campo=campo,
                    problema=err["msg"].removeprefix("Value error, "),
                    valor_recibido=None if err.get("input") is None else str(err["input"])[:120],
                )
            )
        return None, fallas


# --------------------------------------------------------------------------- llamada al modelo


def costo_usd(modelo: str, tokens_entrada: int, tokens_salida: int) -> float:
    precio = PRECIOS_USD_POR_MTOK.get(modelo)
    if precio is None:
        log.warning("Modelo %s sin precio cargado: el costo se informa como 0", modelo)
        return 0.0
    return (tokens_entrada * precio["entrada"] + tokens_salida * precio["salida"]) / 1_000_000


def crear_cliente(simular: Optional[str]) -> anthropic.Anthropic:
    if simular == "sin-conexion":
        # Puerto cerrado en la propia máquina: reproduce una caída de red sin depender de cortar el wifi.
        return anthropic.Anthropic(api_key="simulacion", base_url="http://127.0.0.1:9", max_retries=0, timeout=5.0)
    # El SDK ya reintenta 2 veces los errores transitorios (429, 5xx, red) con espera exponencial.
    return anthropic.Anthropic(max_retries=2, timeout=60.0)


def llamar_modelo(cliente: anthropic.Anthropic, mensaje: str) -> anthropic.types.Message:
    return cliente.messages.create(
        model=MODELO,
        max_tokens=MAX_TOKENS,
        system=SISTEMA,
        output_config={"effort": ESFUERZO},
        messages=[{"role": "user", "content": mensaje}],
    )


def texto_de(respuesta: anthropic.types.Message) -> str:
    return "".join(b.text for b in respuesta.content if b.type == "text")


def error_api(e: Exception, id_mov: str) -> ErrorMotor:
    if isinstance(e, anthropic.RateLimitError):
        tipo, msg = TipoError.API_LIMITE_DE_USO, "Límite de uso de la API alcanzado (429) después de los reintentos."
    elif isinstance(e, (anthropic.AuthenticationError, anthropic.PermissionDeniedError)):
        tipo, msg = TipoError.API_AUTENTICACION, "Credencial de la API inválida o sin permisos. Revisar ANTHROPIC_API_KEY en .env."
    elif isinstance(e, TypeError) and "authentication" in str(e):
        tipo, msg = TipoError.API_AUTENTICACION, "No hay credencial configurada: completar ANTHROPIC_API_KEY en .env o correr `ant auth login`."
    elif isinstance(e, anthropic.BadRequestError) and "credit balance" in str(e.message):
        tipo, msg = TipoError.API_SIN_CREDITO, "La cuenta de la API no tiene crédito. Cargar saldo en platform.claude.com > Billing."
    elif isinstance(e, anthropic.APIConnectionError):  # incluye APITimeoutError
        tipo, msg = TipoError.API_SIN_CONEXION, "No se pudo conectar con la API (sin red o timeout)."
    elif isinstance(e, anthropic.APIStatusError):
        tipo, msg = TipoError.API_OTRO, f"La API devolvió un error HTTP {e.status_code}: {e.message}"
    else:
        tipo, msg = TipoError.API_OTRO, f"Error inesperado: {type(e).__name__}: {e}"
    return ErrorMotor(tipo=tipo, id_movimiento=id_mov, mensaje=msg)


# --------------------------------------------------------------------------- motor


def clasificar(entrada: Entrada, simular: Optional[str] = None) -> Respuesta:
    cliente = crear_cliente(simular)
    medicion = Medicion(modelo=MODELO)
    nota = ""
    fallas: list[CampoFallido] = []
    inicio = time.perf_counter()

    for intento in range(1, MAX_INTENTOS + 1):
        medicion.intentos = intento
        try:
            respuesta = llamar_modelo(cliente, armar_mensaje(entrada, nota))
        except (anthropic.APIError, TypeError) as e:  # TypeError: el SDK no encontró ninguna credencial
            medicion.latencia_ms = round((time.perf_counter() - inicio) * 1000)
            err = error_api(e, entrada.id_movimiento)
            log.error("%s · %s", err.tipo.value, err.mensaje)
            return Respuesta(resultado=err, medicion=medicion)

        medicion.tokens_entrada += respuesta.usage.input_tokens
        medicion.tokens_salida += respuesta.usage.output_tokens
        medicion.costo_usd = costo_usd(MODELO, medicion.tokens_entrada, medicion.tokens_salida)

        if respuesta.stop_reason == "refusal":
            medicion.latencia_ms = round((time.perf_counter() - inicio) * 1000)
            err = ErrorMotor(tipo=TipoError.API_RECHAZO, id_movimiento=entrada.id_movimiento, mensaje="El modelo rechazó la consulta.")
            return Respuesta(resultado=err, medicion=medicion)

        texto = texto_de(respuesta)
        if simular == "salida-invalida":
            # Inyección de falla controlada: reemplaza la respuesta real por una que rompe el contrato,
            # para mostrar el registro del campo, el reintento y el error estructurado.
            texto = json.dumps(
                {
                    "id_movimiento": entrada.id_movimiento,
                    "confianza": 1.4,
                    "codigo_cashflow": "PAGOS_VARIOS",
                    "requiere_revision": False,
                    "motivo": "ok",
                }
            )

        salida, fallas = validar(texto, entrada)
        if salida is not None:
            medicion.latencia_ms = round((time.perf_counter() - inicio) * 1000)
            return Respuesta(resultado=Resultado(salida=salida), medicion=medicion)

        for f in fallas:
            log.warning("Intento %d · validación falló en '%s': %s (recibido: %s)", intento, f.campo, f.problema, f.valor_recibido)
        if intento < MAX_INTENTOS:
            log.info("Reintentando una vez con el detalle de los campos que fallaron...")
            nota = nota_de_reintento(texto, fallas)

    medicion.latencia_ms = round((time.perf_counter() - inicio) * 1000)
    err = ErrorMotor(
        tipo=TipoError.VALIDACION,
        id_movimiento=entrada.id_movimiento,
        mensaje=f"La salida del modelo no pasó la validación en {MAX_INTENTOS} intentos.",
        campos_fallidos=fallas,
    )
    log.error("VALIDACION · %s quedó sin clasificar", entrada.id_movimiento)
    return Respuesta(resultado=err, medicion=medicion)


# --------------------------------------------------------------------------- CLI


def imprimir_tabla(filas: list[dict]) -> None:
    print("\n# | Consulta                         | Esperado            | Obtenido            | ¿Validó? | Tokens (ent/sal) | Costo USD | Latencia ms")
    print("-" * 140)
    for f in filas:
        print(
            f"{f['n']} | {f['consulta'][:32]:<32} | {f['esperado']:<19} | {f['obtenido']:<19} | {f['valido']:<8} | "
            f"{f['tokens_entrada']:>6} / {f['tokens_salida']:<7} | {f['costo_usd']:>9.5f} | {f['latencia_ms']:>11}"
        )
    n = len(filas)
    if n > 1:
        prom = lambda k: sum(f[k] for f in filas) / n  # noqa: E731
        print("-" * 140)
        print(
            f"Promedio{'':<89}{prom('tokens_entrada'):>6.0f} / {prom('tokens_salida'):<7.0f} | "
            f"{prom('costo_usd'):>9.5f} | {prom('latencia_ms'):>11.0f}"
        )
        validas = sum(1 for f in filas if f["valido"] == "sí")
        aciertos = sum(1 for f in filas if f["obtenido"] == f["esperado"])
        print(f"\nValidaron: {validas}/{n} · Coinciden con lo esperado: {aciertos}/{n} ({aciertos / n:.0%})")


def main() -> int:
    parser = argparse.ArgumentParser(description="Motor LLM base · clasificación de movimientos bancarios")
    parser.add_argument("--consulta", type=int, help="Número de consulta (1 a 5) de data/consultas_pe2.json")
    parser.add_argument("--simular", choices=["salida-invalida", "sin-conexion"], help="Inyecta una falla controlada")
    parser.add_argument("--archivo", default=str(RAIZ / "data" / "consultas_pe2.json"))
    args = parser.parse_args()

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    logging.basicConfig(level=logging.INFO, format="  %(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S", stream=sys.stdout)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpx2").setLevel(logging.WARNING)

    consultas = json.loads(Path(args.archivo).read_text(encoding="utf-8"))
    indices = [args.consulta] if args.consulta else range(1, len(consultas) + 1)

    print(f"Modelo: {MODELO} · esfuerzo: {ESFUERZO}" + (f" · SIMULACIÓN: {args.simular}" if args.simular else ""))
    filas = []
    for n in indices:
        c = consultas[n - 1]
        try:
            entrada = Entrada.model_validate(c["entrada"])
        except ValidationError as e:
            print(f"\n[{n}] La entrada no cumple el contrato, no se llama al modelo:\n{e}")
            continue

        print(f"\n[{n}] {c['etiqueta']} · {entrada.id_movimiento}")
        r = clasificar(entrada, simular=args.simular)
        print(r.model_dump_json(indent=2))

        ok = isinstance(r.resultado, Resultado)
        filas.append(
            {
                "n": n,
                "consulta": c["etiqueta"],
                "esperado": c.get("esperado", ""),
                "obtenido": r.resultado.salida.codigo_cashflow.value if ok else f"ERROR {r.resultado.tipo.value}"[:19],
                "valido": "sí" if ok else "no",
                "intentos": r.medicion.intentos,
                "tokens_entrada": r.medicion.tokens_entrada,
                "tokens_salida": r.medicion.tokens_salida,
                "costo_usd": round(r.medicion.costo_usd, 6),
                "latencia_ms": r.medicion.latencia_ms,
            }
        )

    if filas:
        imprimir_tabla(filas)
        if not args.simular:
            guardar_mediciones(filas)
    return 0


def guardar_mediciones(filas: list[dict]) -> None:
    destino = RAIZ / "resultados" / "mediciones_pe2.csv"
    destino.parent.mkdir(exist_ok=True)
    nuevo = not destino.exists()
    with destino.open("a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["fecha_corrida", "modelo", *filas[0].keys()])
        if nuevo:
            w.writeheader()
        ahora = datetime.now().isoformat(timespec="seconds")
        for fila in filas:
            w.writerow({"fecha_corrida": ahora, "modelo": MODELO, **fila})
    print(f"\nMediciones guardadas en {destino.relative_to(RAIZ)}")


if __name__ == "__main__":
    raise SystemExit(main())
