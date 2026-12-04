"""L'informe HTML del banc de fidelitat (encàrrec T-FID), fet a partir del resum.json de bench.fidelitat.

    python -m bench.informe_fidelitat <carpeta amb resum.json>      # el torna a fer

Un sol fitxer, sense res de fora (els gràfics són SVG fets aquí: el banc no afegeix dependències):
- a dalt de tot, la predicció escrita abans de mesurar;
- la taula semàfor (ingenu / sense IA / amb IA / sostre), amb la mitjana i l'interval de confiança del 95 %
  (t de Student, n = execucions), la llavor i les condicions de la màquina;
- per a cada dimensió, un gràfic amb l'original (la part que cap pla no ha vist) i el trànsit simulat de la
  primera execució de cada pla, superposats.

El semàfor compara cada distància amb la referència: el més alt del sostre (dues meitats del mateix log) i
del perfecte (n sessions reals, tantes com en genera el pla amb IA, contra la mateixa part de prova; amb
poques sessions les distàncies pugen per pur atzar). Verd si no passa de 1,25 vegades el límit alt de la
referència (més un marge), groc fins a 3 vegades, vermell més enllà. Els colors només ajuden a llegir; les
xifres són a la cel·la.
"""
import html
import json
import math
import sys
from pathlib import Path

COLORS = {"original": "#222222", "ingenu": "#d9822b", "sense_ia": "#2b6cd9", "amb_ia": "#1f9d55",
          "sostre": "#777777", "perfecte": "#777777"}
SERIES = ("original", "ingenu", "sense_ia", "amb_ia")
MARGIN = {"pct_2xx_gap": 1.0}   # en punts; la resta de distàncies, 0,01
GREEN, AMBER, RED = "#c9efd2", "#fbe8b0", "#f6c6c6"
TOP = 15                        # categories que es dibuixen als gràfics de barres


def esc(text):
    return html.escape(str(text))


def fmt(value):
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return "—"
    if isinstance(value, float):
        return f"{value:.3g}" if abs(value) < 100 else f"{value:.0f}"
    return str(value)


def cell(ci):
    if not ci or ci.get("n", 0) == 0:
        return "—"
    text = fmt(ci["mean"])
    if ci["n"] > 1 and not math.isnan(ci["low"]):
        text += f" <small>[{fmt(ci['low'])}, {fmt(ci['high'])}]</small>"
    return text + f" <small>n={ci['n']}</small>"


def reference_top(*references):
    """El límit alt més gran de les referències que hi són (sostre, perfecte); None si no n'hi ha cap."""
    tops = []
    for ref in references:
        if ref and ref.get("n", 0) > 0 and not math.isnan(ref["mean"]):
            high = ref["high"] if not math.isnan(ref["high"]) else ref["mean"]
            tops.append(max(high, ref["mean"]))
    return max(tops) if tops else None


def light(key, ci, ceiling, perfect=None):
    """El color de la cel·la, comparat amb la referència (sostre o perfecte, el més alt)."""
    top = reference_top(ceiling, perfect)
    if not ci or ci.get("n", 0) == 0 or top is None or math.isnan(ci["mean"]):
        return ""
    margin = MARGIN.get(key, 0.01)
    if ci["mean"] <= 1.25 * top + margin:
        return GREEN
    if ci["mean"] <= 3 * top + 2 * margin:
        return AMBER
    return RED


def predicted_order(summary, key):
    """Sí si ingenu >= sense IA >= amb IA (mitjanes); — si falta alguna."""
    values = [summary.get(label, {}).get(key, {}).get("mean") for label in ("ingenu", "sense_ia", "amb_ia")]
    if any(v is None or math.isnan(v) for v in values):
        return "—"
    return "sí" if values[0] >= values[1] >= values[2] else "no"


# --- gràfics SVG -------------------------------------------------------------------------------------------

def _legend(names, labels, x, y):
    parts = []
    for i, name in enumerate(names):
        parts.append(f'<rect x="{x + i * 120}" y="{y - 9}" width="10" height="10" fill="{COLORS[name]}"/>'
                     f'<text x="{x + i * 120 + 14}" y="{y}" font-size="11">{esc(labels.get(name, name))}</text>')
    return "".join(parts)


def bar_chart(series, labels, title, top=TOP):
    """Barres agrupades de proporcions: `series` = {nom: {categoria: recompte}}."""
    totals = {name: sum(counts.values()) or 1 for name, counts in series.items()}
    original = series.get("original", {})
    categories = sorted(original, key=lambda c: -original[c])[:top]
    rest = sorted({c for counts in series.values() for c in counts} - set(categories),
                  key=lambda c: -max(series[n].get(c, 0) / totals[n] for n in series))
    categories += rest[:max(0, top - len(categories))]
    if not categories:
        return f"<p><em>{esc(title)}: no hi ha dades.</em></p>"
    names = [n for n in SERIES if n in series]
    row, bar = 18, 16 / max(1, len(names))
    width, left, plot = 900, 330, 520
    height = 40 + row * len(categories) + 30
    peak = max(series[n].get(c, 0) / totals[n] for n in names for c in categories) or 1
    out = [f'<svg viewBox="0 0 {width} {height}" width="100%" role="img" aria-label="{esc(title)}">',
           f'<text x="0" y="14" font-size="13" font-weight="bold">{esc(title)}</text>']
    for i, category in enumerate(categories):
        y = 30 + i * row
        out.append(f'<text x="{left - 6}" y="{y + 12}" font-size="10" text-anchor="end">'
                   f'{esc(category[:58])}</text>')
        for j, name in enumerate(names):
            share = series[name].get(category, 0) / totals[name]
            out.append(f'<rect x="{left}" y="{y + j * bar:.1f}" width="{plot * share / peak:.1f}" '
                       f'height="{bar - 1:.1f}" fill="{COLORS[name]}"><title>{esc(labels.get(name, name))}: '
                       f'{share:.1%}</title></rect>')
    out.append(_legend(names, labels, left, height - 8))
    out.append("</svg>")
    return "".join(out)


def line_chart(series, labels, title, xlabel, ylabel, log_x=False):
    """Línies: `series` = {nom: [(x, y), ...]}."""
    names = [n for n in SERIES if series.get(n)]
    if not names:
        return f"<p><em>{esc(title)}: no hi ha dades.</em></p>"
    tx = (lambda v: math.log10(1 + max(v, 0))) if log_x else (lambda v: v)
    xs = [tx(x) for n in names for x, _ in series[n]]
    ys = [y for n in names for _, y in series[n]]
    x0, x1 = min(xs), max(xs)
    y0, y1 = min(0, min(ys)), max(ys)
    x1 = x1 if x1 > x0 else x0 + 1
    y1 = y1 if y1 > y0 else y0 + 1
    width, height, left, bottom, plot_w, plot_h = 900, 300, 60, 250, 800, 210
    px = lambda x: left + (tx(x) - x0) / (x1 - x0) * plot_w
    py = lambda y: bottom - (y - y0) / (y1 - y0) * plot_h
    out = [f'<svg viewBox="0 0 {width} {height}" width="100%" role="img" aria-label="{esc(title)}">',
           f'<text x="0" y="14" font-size="13" font-weight="bold">{esc(title)}</text>',
           f'<line x1="{left}" y1="{bottom}" x2="{left + plot_w}" y2="{bottom}" stroke="#999"/>',
           f'<line x1="{left}" y1="{bottom}" x2="{left}" y2="{bottom - plot_h}" stroke="#999"/>',
           f'<text x="{left + plot_w}" y="{bottom + 28}" font-size="10" text-anchor="end">{esc(xlabel)}'
           f'{" (escala log)" if log_x else ""}</text>',
           f'<text x="4" y="{bottom - plot_h - 6}" font-size="10">{esc(ylabel)}</text>']
    for value in (x0, (x0 + x1) / 2, x1):
        raw = (10 ** value - 1) if log_x else value
        out.append(f'<text x="{left + (value - x0) / (x1 - x0) * plot_w:.1f}" y="{bottom + 14}" font-size="10" '
                   f'text-anchor="middle">{fmt(float(raw))}</text>')
    for value in (y0, (y0 + y1) / 2, y1):
        out.append(f'<text x="{left - 4}" y="{py(value) + 3:.1f}" font-size="10" text-anchor="end">'
                   f'{fmt(float(value))}</text>')
    for name in names:
        points = " ".join(f"{px(x):.1f},{py(y):.1f}" for x, y in series[name])
        dash = ' stroke-dasharray="5 3"' if name == "original" else ""
        out.append(f'<polyline points="{points}" fill="none" stroke="{COLORS[name]}" stroke-width="2"{dash}>'
                   f'<title>{esc(labels.get(name, name))}</title></polyline>')
    out.append(_legend(names, labels, left, height - 6))
    out.append("</svg>")
    return "".join(out)


def quantile_series(profiles, key):
    from bench.metrics import PROFILE_QUANTILES
    return {name: list(zip(p.get(key, []), PROFILE_QUANTILES)) for name, p in profiles.items()
            if p.get(key)}


def charts(report):
    profiles, labels = report.get("profiles", {}), {**report.get("names", {}), "original": "Original (prova)"}
    if not profiles:
        return "<p><em>No hi ha execucions: no hi ha gràfics.</em></p>"
    parts = []
    for key, title in (("endpoints", "Endpoints: proporció de peticions"),
                       ("first_request", "Primera petició de la visita: proporció"),
                       ("bigrams", "Bigrames (petició → següent): proporció")):
        parts.append(bar_chart({n: p.get(key, {}) for n, p in profiles.items()}, labels, title))
    types = report.get("visit_types", {})
    if any(types.values()):
        first = next(v for v in types.values() if v)
        series = {"original": {f"grup {g}": n for g, n in first["original"].items()}}
        for name, value in types.items():
            if value:
                series[name] = {f"grup {g}": n for g, n in value["generated"].items()}
        parts.append(bar_chart(series, labels, f"Tipus de visita ({first['groups']} grups de l'original)"))
    for key, title, xlabel in (("pauses_s", "Pauses entre peticions (distribució acumulada)", "segons"),
                               ("session_length", "Llargada de la visita (distribució acumulada)", "peticions"),
                               ("session_duration_s", "Durada de la visita (distribució acumulada)", "segons")):
        parts.append(line_chart(quantile_series(profiles, key), labels, title, xlabel, "percentil",
                                log_x=key != "session_length"))
    shape = {}
    for name, p in profiles.items():
        bins = p.get("time_shape", {})
        total = sum(bins.values()) or 1
        shape[name] = [(int(k), v / total) for k, v in sorted(bins.items(), key=lambda kv: int(kv[0]))]
    parts.append(line_chart(shape, labels, "Forma al llarg del temps (proporció de peticions per franja)",
                            "franja", "proporció"))
    parts.append(bar_chart({n: {"2xx": p.get("pct_2xx") or 0, "no 2xx": 100 - (p.get("pct_2xx") or 0)}
                            for n, p in profiles.items() if p.get("pct_2xx") == p.get("pct_2xx")},
                           labels, "% de respostes 2xx"))
    bodies = report.get("body_quantiles", {})
    fields = sorted({f for b in bodies.values() if b for f in b["fields"]})
    for field in fields[:8]:
        series = {}
        for name, b in bodies.items():
            if b and field in b["fields"]:
                series.setdefault("original", list(zip(b["fields"][field]["original"], (10, 25, 50, 75, 90))))
                series[name] = list(zip(b["fields"][field]["generated"], (10, 25, 50, 75, 90)))
        parts.append(line_chart(series, labels, f"Body · {field}: quantils 10, 25, 50, 75 i 90", "valor",
                                "percentil"))
    missing = sorted({m for b in bodies.values() if b for m in b["missing"]})
    if missing:
        parts.append(f"<p>Camps dels bodies de l'original que algun trànsit simulat no porta: "
                     f"{esc(', '.join(missing))}.</p>")
    return "\n".join(f'<div class="chart">{p}</div>' for p in parts)


def table(report):
    summary = report.get("summary", {})
    columns = [c for c in ("ingenu", "sense_ia", "amb_ia", "sostre", "perfecte") if c in summary]
    names = report.get("names", {})
    head = "".join(f"<th>{esc(names.get(c, c))}</th>" for c in columns)
    rows = []
    for key, name in report.get("dimensions", []):
        ceiling = summary.get("sostre", {}).get(key)
        perfect = summary.get("perfecte", {}).get(key)
        cells = []
        for column in columns:
            ci = summary[column].get(key)
            color = light(key, ci, ceiling, perfect) if column not in ("sostre", "perfecte") else ""
            style = f' style="background:{color}"' if color else ""
            cells.append(f"<td{style}>{cell(ci)}</td>")
        rows.append(f"<tr><th>{esc(name)}</th>{''.join(cells)}<td>{predicted_order(summary, key)}</td></tr>")
    if report.get("contra") == "eco":
        no_2xx = fmt(report.get("original", {}).get("pct_no_2xx_log"))
        cells = "".join(f"<td>{no_2xx} %</td>" if c not in ("sostre", "perfecte") else "<td>—</td>"
                        for c in columns)
        rows.append(f"<tr><th>% no 2xx de l'original <small>({esc(report['original'].get('eco_note', ''))})"
                    f"</small></th>{cells}<td></td></tr>")
    return (f'<table><tr><th>Dimensió (0 = idèntic)</th>{head}<th>Ordre predit?</th></tr>{"".join(rows)}</table>'
            "<p><small>Mitjana [interval de confiança del 95 %, t de Student] i n. «Ordre predit?»: sí si la "
            "mitjana de l'ingenu ≥ la de sense IA ≥ la d'amb IA.</small></p>")


def conditions(report):
    original = report.get("original", {})
    lines = [
        f"<li>Log: <code>{esc(report.get('log'))}</code>; contra <strong>{esc(report.get('contra'))}</strong>; "
        f"{report.get('runs')} execucions de {report.get('duration_s')} s per pla; partició "
        f"{report.get('split')} / {round(1 - report.get('split', 0), 2)} per sessions amb la llavor "
        f"<strong>{report.get('seed')}</strong>; sostre amb {report.get('sostre_runs')} particions 50/50 "
        f"(llavors {report.get('seed')}…); perfecte amb {report.get('perfecte', {}).get('runs', 0)} mostres de "
        f"{report.get('perfecte', {}).get('sessions', 0)} sessions reals de l'entrenament.</li>",
        f"<li>Partició: <code>{esc(json.dumps(report.get('partition', {}), ensure_ascii=False))}</code></li>",
        f"<li>Propietats de JMeter (les mateixes per als 3 plans): "
        f"<code>{esc(json.dumps(report.get('properties', {})))}</code>; arguments comuns de main.py: "
        f"<code>{esc(' '.join(report.get('plan_args', [])) or '—')}</code></li>",
        f"<li>Respostes no 2xx de l'original: <strong>{fmt(original.get('pct_no_2xx_log'))} %</strong> "
        f"(log sencer); a la part de prova, {fmt(100 - original.get('pct_2xx_prova', float('nan')))} %.</li>",
    ]
    for label, plan in report.get("plans", {}).items():
        lines.append(f"<li>Pla {esc(report.get('names', {}).get(label, label))}: <code>{esc(plan.get('command'))}"
                     f"</code> · sha256 <code>{esc(plan.get('sha256', '')[:16])}…</code> · usuaris del pla "
                     f"{plan.get('vusers_del_pla')}</li>")
    for when in ("machine_start", "machine_end"):
        lines.append(f"<li>Màquina ({'inici' if when == 'machine_start' else 'final'}): "
                     f"<code>{esc(json.dumps(report.get(when, {}), ensure_ascii=False))}</code></li>")
    lines.append(f"<li>Temps total: {report.get('elapsed_s')} s. Ordre: <code>{esc(report.get('command'))}"
                 f"</code></li>")
    return "<ul>" + "".join(lines) + "</ul>"


def render(report):
    note = ""
    if report.get("contra") == "eco":
        note = (f'<p class="note"><strong>% de respostes no 2xx de l\'original: '
                f'{fmt(report.get("original", {}).get("pct_no_2xx_log"))} %.</strong> Nota: '
                f'{esc(report.get("original", {}).get("eco_note", ""))}.</p>')
    return f"""<!DOCTYPE html>
<html lang="ca"><head><meta charset="utf-8"><title>Banc de fidelitat · {esc(Path(report.get('log', '')).name)}</title>
<style>
body {{ font-family: -apple-system, Helvetica, Arial, sans-serif; max-width: 980px; margin: 2em auto; color: #222; }}
table {{ border-collapse: collapse; width: 100%; font-size: 13px; }}
th, td {{ border: 1px solid #ccc; padding: 4px 6px; text-align: left; vertical-align: top; }}
.prediction {{ background: #eef3fb; border-left: 4px solid #2b6cd9; padding: 0.6em 1em; }}
.note {{ background: #fff4e0; border-left: 4px solid #d9822b; padding: 0.6em 1em; }}
.chart {{ margin: 1.5em 0; }}
code {{ font-size: 11px; word-break: break-all; }}
</style></head><body>
<h1>Banc de fidelitat · {esc(Path(report.get('log', '')).name)} · contra {esc(report.get('contra'))}</h1>
<p class="prediction">{esc(report.get('prediction', ''))}</p>
<p class="mode"><strong>Mode: {"amb la corba horària (--curva-horaria: curva_horaria=1 i rampup=0 per als tres plans, com l'escenari «habitual» del laboratori)" if report.get("curva_horaria") else "sense la corba horària (STORM per defecte: el pla amb IA porta la corba però apagada, i la forma al llarg del temps es mesura amb el pic constant)"}.</strong></p>
{note}
<h2>Semàfor</h2>
{table(report)}
<h2>Condicions</h2>
{conditions(report)}
<h2>Original contra simulat, dimensió a dimensió</h2>
<p>L'original és la part del log que cap pla no ha vist; el simulat, la primera execució de cada pla.</p>
{charts(report)}
</body></html>
"""


def write(report, path):
    path = Path(path)
    path.write_text(render(report), encoding="utf-8")
    return path


def main(argv=None):
    folder = Path((argv or sys.argv[1:])[0])
    report = json.loads((folder / "resum.json").read_text(encoding="utf-8"))
    print(write(report, folder / "informe_fidelitat.html"))


if __name__ == "__main__":
    main()
