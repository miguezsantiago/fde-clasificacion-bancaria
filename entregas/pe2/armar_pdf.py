"""Arma el HTML de la PE2 con la salida real de las corridas (resultados/*.txt y el CSV)."""
import csv
import html
import re
import subprocess
import sys
from pathlib import Path

RAIZ = Path(sys.argv[1])
R = RAIZ / "resultados"
plantilla = (RAIZ / "entregas/pe2/plantilla.html").read_text(encoding="utf-8")


def colorear(texto: str) -> str:
    out = []
    for linea in html.escape(texto).splitlines():
        if linea.startswith("&gt; "):
            linea = f'<span class="cmd">{linea}</span>'
        elif " WARNING " in linea or " INFO " in linea:
            linea = f'<span class="warn">{linea}</span>'
        elif " ERROR " in linea:
            linea = f'<span class="err">{linea}</span>'
        elif '"ok": true' in linea:
            linea = f'<span class="ok">{linea}</span>'
        out.append(linea)
    return "\n".join(out)


def sin_tabla(texto: str) -> str:
    return texto.split("\n# |")[0].rstrip()


ENUM = re.compile(r"Input should be 'COBRANZA_CLIENTES', .*? or 'REQUIERE_REVISION'")

# 02 · éxito: consulta 4 (la confusa) del run completo
run = (R / "corrida_5_consultas.txt").read_text(encoding="utf-8")
cabecera = run.splitlines()[0]
bloque4 = run[run.index("[4]"): run.index("[5]")].rstrip()
exito = f"> python src/motor.py   (extracto: consulta 4 de 5)\n{cabecera}\n\n{bloque4}"

# 03 · errores
val = sin_tabla((R / "corrida_error_validacion.txt").read_text(encoding="utf-8"))
val = ENUM.sub("Input should be 'COBRANZA_CLIENTES', 'OTROS_INGRESOS', […] or 'REQUIERE_REVISION'", val)
val = "> python src/motor.py --consulta 1 --simular salida-invalida\n" + val
api = sin_tabla((R / "corrida_error_api.txt").read_text(encoding="utf-8"))
api = "> python src/motor.py --consulta 1 --simular sin-conexion\n" + api
# compactar el JSON del error de API para que entre en una página
api = re.sub(r'\n\s+"campos_fallidos": \[\],', "", api)

# 04 · tabla
filas = list(csv.DictReader((R / "mediciones_pe2.csv").open(encoding="utf-8")))
opus = [f for f in filas if f["modelo"] == "claude-opus-5-5"]
haiku = [f for f in filas if f["modelo"] == "claude-haiku-5-5"]
prom = lambda fs, k: sum(float(f[k]) for f in fs) / len(fs)  # noqa: E731
t = ['<table><tr><th>#</th><th>Consulta</th><th>Esperado</th><th>Obtenido</th><th>¿Validó?</th>'
     '<th class="num">Tokens entrada / salida</th><th class="num">Costo USD</th><th class="num">Latencia ms</th></tr>']
for f in opus:
    t.append(f'<tr><td>{f["n"]}</td><td>{html.escape(f["consulta"])}</td><td><code>{f["esperado"]}</code></td>'
             f'<td><code>{f["obtenido"]}</code></td><td>{f["valido"]}</td>'
             f'<td class="num">{f["tokens_entrada"]} / {f["tokens_salida"]}</td>'
             f'<td class="num">{float(f["costo_usd"]):.5f}</td><td class="num">{f["latencia_ms"]}</td></tr>')
t.append(f'<tr class="avg"><td></td><td colspan="3">Promedio</td><td>5/5</td>'
         f'<td class="num">{prom(opus, "tokens_entrada"):.0f} / {prom(opus, "tokens_salida"):.0f}</td>'
         f'<td class="num">{prom(opus, "costo_usd"):.5f}</td><td class="num">{prom(opus, "latencia_ms"):.0f}</td></tr></table>')
tabla = "\n".join(t)

# 06 · repo
archivos = subprocess.run(["git", "ls-files", "--cached", "--others", "--exclude-standard"], cwd=RAIZ,
                          capture_output=True, text=True, encoding="utf-8").stdout.split()
arbol = "&gt; git ls-files\n" + html.escape("\n".join(sorted(archivos)))

salida = (plantilla
          .replace("{{EXITO}}", colorear(exito))
          .replace("{{ERROR_VAL_LOG}}", colorear(val[:val.index("\n{")]))
          .replace("{{ERROR_VAL_JSON}}", colorear(val[val.index("\n{") + 1:]))
          .replace("{{ERROR_API}}", colorear(api))
          .replace("{{TABLA}}", tabla)
          .replace("{{HAIKU_COSTO}}", f"{prom(haiku, 'costo_usd'):.5f}")
          .replace("{{HAIKU_X}}", f"{prom(opus, 'costo_usd') / prom(haiku, 'costo_usd'):.0f}")
          .replace("{{HAIKU_LAT}}", f"{prom(haiku, 'latencia_ms'):.0f}")
          .replace("{{ARBOL}}", arbol)
          .replace("{{ENV_EXAMPLE}}", html.escape((RAIZ / ".env.example").read_text(encoding="utf-8").strip()))
          .replace("{{GITIGNORE}}", html.escape((RAIZ / ".gitignore").read_text(encoding="utf-8").strip())))
assert "{{" not in salida, "quedó un marcador sin reemplazar"
Path(sys.argv[2]).write_text(salida, encoding="utf-8")
print("ok")
