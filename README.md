# Caso de práctica · Curso FDE (Coderhouse)

Cierre semanal de caja automático: del extracto bancario al tablero de saldos, para una agencia de paid media.

- **Datos:** ficticios. Se parte de números reales desfigurados (factor no redondo + variación ±15% por fila). Nombres, CUITs, proveedores y fechas se reemplazan.
- **Repo:** **público** desde la PE2 (16/12/2026), para que el equipo docente pueda revisarlo. No se sube nada real: ni datos, ni nombres, ni la estructura real de códigos.
- **Vínculo con btw:** lo aprendido en cada módulo se pasa, ya abstraído, a `btw-metodo` (ver su `ROADMAP.md`).

## PE1 · Ficha del caso (entregada 09/12/2026)
La carpeta `pe1/` queda **solo en local** (está en `.gitignore`): tiene datos reales del relevamiento.

## PE2 · Motor LLM base y validación estructurada

Recibe un movimiento del extracto bancario, se lo pasa a Claude con un prompt de plantilla y devuelve un código de cashflow validado con Pydantic, junto con lo que costó (tokens y USD) y lo que tardó (ms). Si no hay evidencia suficiente, devuelve `REQUIERE_REVISION` en lugar de adivinar.

```
├── README.md
├── requirements.txt
├── .env.example            nombres de variables, sin valores
├── .gitignore              incluye .env
├── data/consultas_pe2.json 5 movimientos ficticios (incluye uno confuso y uno fuera de tema)
├── resultados/             mediciones de cada corrida (CSV)
└── src/
    ├── motor.py            llamada al modelo, medición, reintento y errores
    ├── contrato.py         clases Entrada y Salida (Pydantic) y plan de códigos
    └── prompts/            plantillas del prompt (sistema y usuario), fuera del código
```

### Cómo correrlo desde un clon limpio (Windows · PowerShell)

```powershell
git clone https://github.com/miguezsantiago/fde-clasificacion-bancaria.git
cd fde-clasificacion-bancaria
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env      # y completar ANTHROPIC_API_KEY en .env
python src/motor.py              # corre las 5 consultas y muestra la tabla de medición
```

En macOS o Linux: `source .venv/bin/activate` y `cp .env.example .env`.

| Comando | Qué hace |
|---|---|
| `python src/motor.py` | Corre las 5 consultas, imprime la tabla con los promedios y la guarda en `resultados/mediciones_pe2.csv` |
| `python src/motor.py --consulta 4` | Corre una sola consulta |
| `python src/motor.py --consulta 1 --simular salida-invalida` | Inyecta una respuesta que rompe el contrato: muestra el campo que falló, el reintento y el error estructurado |
| `python src/motor.py --consulta 1 --simular sin-conexion` | Simula una caída de red: error de API capturado y estructurado |

### Qué pasa cuando algo falla
- **La respuesta no valida:** se registra cada campo que falló, se reintenta **una vez** con ese detalle y, si vuelve a fallar, se devuelve un `ErrorMotor` de tipo `VALIDACION`. El movimiento queda para revisión humana, nunca se clasifica a ciegas.
- **Error de la API** (límite de uso, sin conexión, credencial inválida): el SDK reintenta 2 veces los errores transitorios; si persiste, se devuelve un `ErrorMotor` con el tipo de falla.
- **Privacidad:** el CUIT de la contraparte nunca se envía al modelo; solo se informa si el banco lo trajo o no.

## Cómo sigue el método btw
Este caso aplica el método de [`btw-metodo`](https://github.com/miguezsantiago/btw-metodo) de punta a punta. Lo que se aprende acá vuelve al método ya abstraído, sin datos del caso.

| Entrega | Fase del método btw |
|---|---|
| PE1 | 01 Pre-kickoff · 02 Kickoff · 03 Relevamiento · 05 MVP |
| PE2–PE5 | 06 Construcción |
| PE6–PE7 | 07 Calidad |
| PE8 | 08 Operación |
| PE9 | 09 Traspaso |
| PE10 | 10 Cierre |

## Entregas en la plataforma de Coderhouse

Cada pre-entrega la sube Santi a la plataforma cuando está completa. Nunca se sube un borrador: la corrección cuenta para la nota.

| PE | Qué se sube | Fecha límite | Estado |
|---|---|---|---|
| PE1 | PDF `FDE_PE1_Miguez_Santiago.pdf` (3–4 páginas, sin código) | 09/12/2026 | ✅ Entregada |
| PE2 | Link al repo con la etiqueta `pe2` + PDF `entregas/pe2/FDE_PE2_Miguez_Santiago.pdf` (2 páginas) | `A CONFIRMAR` | Lista para subir |
| PE3–PE8 | Link al repo con la etiqueta de cada entrega (`pe3`…`pe8`) + PDF si lo piden | `A CONFIRMAR` | — |
| PE9 | PDF del kit de traspaso y ROI (3–5 páginas) | `A CONFIRMAR` | — |
| PE10 | Repo **público** con la etiqueta `final` + PDF del dossier + link a la demo | `A CONFIRMAR` | — |

**Antes de cada subida:** revisar que no haya datos reales de la agencia (nombres, CUITs, montos sin desfigurar).
