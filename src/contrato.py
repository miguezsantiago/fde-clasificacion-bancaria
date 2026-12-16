"""Contrato de datos del motor: qué entra y qué tiene que salir.

Sale de la historia H1 de la PE1: "quiero que el cashflow semanal se arme solo y
me deje únicamente los casos dudosos". Cada movimiento del extracto entra como
`Entrada` y sale como `Salida` con un código de cashflow de una lista cerrada,
o marcado como `REQUIERE_REVISION` si no hay evidencia suficiente.

Datos ficticios: el plan de códigos es genérico, no el plan real de la agencia.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from enum import Enum
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, field_validator

# Criterio de la PE1 (H1 · Evidencia): con confianza menor a 0,8 no se clasifica.
UMBRAL_CONFIANZA = 0.8


class Moneda(str, Enum):
    ARS = "ARS"
    USD = "USD"


class CodigoCashflow(str, Enum):
    """Plan de códigos genérico (ficticio) + los dos valores especiales de la PE1."""

    COBRANZA_CLIENTES = "COBRANZA_CLIENTES"
    OTROS_INGRESOS = "OTROS_INGRESOS"
    PAGO_PROVEEDORES_MEDIOS = "PAGO_PROVEEDORES_MEDIOS"
    PAGO_PROVEEDORES_SERVICIOS = "PAGO_PROVEEDORES_SERVICIOS"
    SUELDOS_Y_CARGAS = "SUELDOS_Y_CARGAS"
    IMPUESTOS = "IMPUESTOS"
    GASTOS_BANCARIOS = "GASTOS_BANCARIOS"
    FINANCIEROS = "FINANCIEROS"
    RETIRO_SOCIOS = "RETIRO_SOCIOS"
    INTERNO_SIN_FLUJO = "INTERNO_SIN_FLUJO"
    REQUIERE_REVISION = "REQUIERE_REVISION"


# Signo que tiene que tener el monto para cada código (+1 ingreso, -1 egreso).
# Los códigos que no figuran aceptan cualquier signo.
SIGNO_ESPERADO: dict[CodigoCashflow, int] = {
    CodigoCashflow.COBRANZA_CLIENTES: 1,
    CodigoCashflow.OTROS_INGRESOS: 1,
    CodigoCashflow.PAGO_PROVEEDORES_MEDIOS: -1,
    CodigoCashflow.PAGO_PROVEEDORES_SERVICIOS: -1,
    CodigoCashflow.SUELDOS_Y_CARGAS: -1,
    CodigoCashflow.IMPUESTOS: -1,
    CodigoCashflow.GASTOS_BANCARIOS: -1,
    CodigoCashflow.RETIRO_SOCIOS: -1,
}

PATRON_ID = r"^MOV-\d{8}-\d{3}$"  # MOV-AAAAMMDD-NNN


class Entrada(BaseModel):
    """Un movimiento del extracto bancario, tal como sale del banco."""

    model_config = ConfigDict(extra="forbid")

    id_movimiento: str = Field(pattern=PATRON_ID, examples=["MOV-20261201-001"])
    fecha: date
    descripcion_banco: str = Field(min_length=3, max_length=200)
    codigo_transaccion_banco: Optional[str] = Field(default=None, pattern=r"^[A-Z0-9]{2,6}$")
    monto: Decimal = Field(description="Positivo = ingreso, negativo = egreso")
    moneda: Moneda
    cuit_contraparte: Optional[str] = Field(default=None, pattern=r"^\d{2}-\d{8}-\d$")

    @field_validator("fecha")
    @classmethod
    def fecha_no_futura(cls, v: date) -> date:
        if v > date.today():
            raise ValueError("la fecha del movimiento no puede ser futura")
        return v

    @field_validator("monto")
    @classmethod
    def monto_valido(cls, v: Decimal) -> Decimal:
        if v == 0:
            raise ValueError("un movimiento con monto 0 no es un movimiento")
        if abs(v) > Decimal("1000000000"):
            raise ValueError("monto fuera de rango (más de 1.000 millones)")
        return v


class Salida(BaseModel):
    """Lo que el modelo tiene que devolver por cada movimiento.

    Reglas de validación:
      1. codigo_cashflow: solo valores del Enum (lista cerrada).
      2. confianza: rango 0 a 1.
      3. id_movimiento: patrón MOV-AAAAMMDD-NNN y tiene que coincidir con la entrada.
      4. motivo: entre 15 y 300 caracteres (nada de "ok" o "proveedor").
      5. Umbral: con confianza < 0,8 el código tiene que ser REQUIERE_REVISION.
      6. Signo: el código tiene que ser coherente con el signo del monto
         (una cobranza no puede ser un débito).
      7. requiere_revision tiene que ser True si el código es REQUIERE_REVISION.
    """

    model_config = ConfigDict(extra="forbid")

    id_movimiento: str = Field(pattern=PATRON_ID)
    confianza: float = Field(ge=0, le=1)
    codigo_cashflow: CodigoCashflow
    requiere_revision: bool
    motivo: str = Field(min_length=15, max_length=300)

    @field_validator("id_movimiento")
    @classmethod
    def mismo_id_que_la_entrada(cls, v: str, info: ValidationInfo) -> str:
        entrada = (info.context or {}).get("entrada")
        if entrada is not None and v != entrada.id_movimiento:
            raise ValueError(f"no coincide con la entrada ({entrada.id_movimiento})")
        return v

    @field_validator("codigo_cashflow")
    @classmethod
    def umbral_y_signo(cls, v: CodigoCashflow, info: ValidationInfo) -> CodigoCashflow:
        confianza = info.data.get("confianza")
        if (
            confianza is not None
            and confianza < UMBRAL_CONFIANZA
            and v != CodigoCashflow.REQUIERE_REVISION
        ):
            raise ValueError(
                f"con confianza {confianza} (< {UMBRAL_CONFIANZA}) el código tiene que ser REQUIERE_REVISION"
            )
        entrada = (info.context or {}).get("entrada")
        signo = SIGNO_ESPERADO.get(v)
        if entrada is not None and signo is not None:
            signo_monto = 1 if entrada.monto > 0 else -1
            if signo != signo_monto:
                tipo = "ingreso" if signo_monto > 0 else "egreso"
                raise ValueError(f"{v.value} no es coherente con un {tipo} (monto {entrada.monto})")
        return v

    @field_validator("requiere_revision")
    @classmethod
    def revision_coherente(cls, v: bool, info: ValidationInfo) -> bool:
        if info.data.get("codigo_cashflow") == CodigoCashflow.REQUIERE_REVISION and not v:
            raise ValueError("tiene que ser true si el código es REQUIERE_REVISION")
        return v
