"""Funnel metrics with confidence intervals and cautious, data-backed insights.

Counts per person are small, so every rate carries a 95% Wilson interval and
insights are only emitted above a minimum sample size. Insights are hypotheses
about correlation, never claims of causation.
"""

from __future__ import annotations

import math
import sqlite3
from dataclasses import dataclass, field

from .text import norm

MIN_SAMPLE = 10
RESPONSE_STATES = {
    "recruiter_screen",
    "technical",
    "final",
    "offer",
    "accepted",
    "declined",
    "rejected",
}
RECRUITER_PLUS = {"recruiter_screen", "technical", "final", "offer", "accepted", "declined"}
TECHNICAL_PLUS = {"technical", "final", "offer", "accepted", "declined"}
OFFER_PLUS = {"offer", "accepted", "declined"}
CATEGORIES = [
    ("dados", ["data", "dados", "analytics", "bi ", "analista de dados"]),
    ("ia/ml", ["machine learning", "ml ", "ai ", " ia ", "llm", "cientista"]),
    ("devops/sre", ["devops", "sre", "platform", "infra", "cloud"]),
    ("mobile", ["mobile", "android", "ios", "flutter"]),
    ("frontend", ["frontend", "front-end", "front end", "react"]),
    ("fullstack", ["fullstack", "full stack", "full-stack"]),
    ("backend", ["backend", "back-end", "back end", "api"]),
    ("qa", ["qa", "quality", "teste", "test"]),
    ("produto/design", ["product", "produto", "design", "ux", "ui "]),
    ("segurança", ["security", "seguranca", "appsec"]),
]


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n == 0:
        return 0.0, 0.0
    p = k / n
    denom = 1 + z * z / n
    center = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return max(0.0, center - half), min(1.0, center + half)


@dataclass
class Rate:
    label: str
    k: int
    n: int

    @property
    def value(self) -> float:
        return self.k / self.n if self.n else 0.0

    def describe(self) -> str:
        if not self.n:
            return f"{self.label}: sem dados"
        low, high = wilson(self.k, self.n)
        warn = "" if self.n >= MIN_SAMPLE else " (amostra pequena)"
        return (
            f"{self.label}: {self.k}/{self.n} = {self.value:.0%} "
            f"(IC 95%: {low:.0%}–{high:.0%}){warn}"
        )


@dataclass
class Report:
    counts: dict[str, int] = field(default_factory=dict)
    conversions: list[Rate] = field(default_factory=list)
    by_source: list[Rate] = field(default_factory=list)
    by_score: list[Rate] = field(default_factory=list)
    by_category: list[Rate] = field(default_factory=list)
    costs: dict[str, float] = field(default_factory=dict)
    insights: list[str] = field(default_factory=list)


def category(title: str) -> str:
    t = f" {norm(title)} "
    for name, keys in CATEGORIES:
        if any(k in t for k in keys):
            return name
    return "outros"


def _visited(conn: sqlite3.Connection) -> dict[int, set[str]]:
    visited: dict[int, set[str]] = {}
    for row in conn.execute("SELECT application_id, to_status FROM application_events"):
        visited.setdefault(row["application_id"], set()).add(row["to_status"])
    return visited


def build_report(conn: sqlite3.Connection) -> Report:
    report = Report()
    visited = _visited(conn)
    found = conn.execute("SELECT COUNT(*) FROM jobs WHERE duplicate_of IS NULL").fetchone()[0]
    relevant = conn.execute(
        "SELECT COUNT(*) FROM matches m JOIN profile_versions p ON p.id = m.profile_version "
        "WHERE p.is_current = 1 AND m.score >= 60 AND m.label != 'incompatível'"
    ).fetchone()[0]
    apps = conn.execute(
        "SELECT a.id, a.applied_at, j.source, j.title, "
        "(SELECT m.label FROM matches m JOIN profile_versions p ON p.id = m.profile_version "
        " WHERE m.job_id = a.job_id AND p.is_current = 1) AS label "
        "FROM applications a JOIN jobs j ON j.id = a.job_id"
    ).fetchall()
    prepared = [a for a in apps if visited.get(a["id"], set()) & {"preparing", "ready", "applied"}]
    sent = [a for a in apps if a["applied_at"]]

    def reached(app, states) -> bool:  # noqa: ANN001
        return bool(visited.get(app["id"], set()) & states)

    responses = [a for a in sent if reached(a, RESPONSE_STATES)]
    recruiter = [a for a in sent if reached(a, RECRUITER_PLUS)]
    technical = [a for a in sent if reached(a, TECHNICAL_PLUS)]
    offers = [a for a in sent if reached(a, OFFER_PLUS)]
    rejections = [a for a in sent if reached(a, {"rejected"})]
    report.counts = {
        "vagas encontradas": found,
        "vagas relevantes (nota ≥ 60)": relevant,
        "candidaturas preparadas": len(prepared),
        "candidaturas enviadas": len(sent),
        "respostas recebidas": len(responses),
        "entrevistas com recrutador": len(recruiter),
        "entrevistas técnicas": len(technical),
        "rejeições": len(rejections),
        "ofertas": len(offers),
    }
    report.conversions = [
        Rate("relevantes / encontradas", relevant, found),
        Rate("enviadas / preparadas", len(sent), len(prepared)),
        Rate("respostas / enviadas", len(responses), len(sent)),
        Rate("recrutador / enviadas", len(recruiter), len(sent)),
        Rate("técnica / recrutador", len(technical), len(recruiter)),
        Rate("ofertas / técnica", len(offers), len(technical)),
    ]

    def grouped(key) -> list[Rate]:  # noqa: ANN001
        groups: dict[str, list] = {}
        for app in sent:
            groups.setdefault(key(app), []).append(app)
        return [
            Rate(
                f"respostas em {name}",
                sum(1 for a in items if reached(a, RESPONSE_STATES)),
                len(items),
            )
            for name, items in sorted(groups.items())
        ]

    report.by_source = grouped(lambda a: a["source"])
    report.by_score = grouped(lambda a: a["label"] or "sem nota")
    report.by_category = grouped(lambda a: category(a["title"]))

    month = conn.execute(
        "SELECT COALESCE(SUM(cost_usd), 0) FROM llm_calls WHERE created_at >= date('now', 'start of month')"
    ).fetchone()[0]
    total = conn.execute("SELECT COALESCE(SUM(cost_usd), 0) FROM llm_calls").fetchone()[0]
    report.costs = {
        "IA no mês (US$)": round(month, 4),
        "IA total (US$)": round(total, 4),
        "IA por candidatura enviada (US$)": round(total / len(sent), 4) if sent else 0.0,
    }
    for row in conn.execute(
        "SELECT task, SUM(cost_usd) AS c, COUNT(*) AS n FROM llm_calls GROUP BY task ORDER BY c DESC"
    ):
        report.costs[f"  {row['task']} ({row['n']} chamadas)"] = round(row["c"], 4)
    report.insights = insights(report)
    return report


def insights(report: Report) -> list[str]:
    out: list[str] = []
    c = report.counts
    rates = {r.label: r for r in report.conversions}
    found, relevant = c["vagas encontradas"], c["vagas relevantes (nota ≥ 60)"]
    if found >= 50 and relevant / found < 0.05:
        out.append(
            "Menos de 5% das vagas encontradas são relevantes. Hipótese: fontes ou consultas "
            "desalinhadas com seu perfil; revise empresas monitoradas e termos de busca."
        )
    if relevant >= MIN_SAMPLE and c["candidaturas preparadas"] < 0.2 * relevant:
        out.append(
            "Muitas vagas relevantes não chegam a ser preparadas. Hipótese: gargalo de tempo na "
            "triagem; experimente reservar um horário fixo e usar 'nextrampo daily'."
        )
    resp = rates["respostas / enviadas"]
    if resp.n >= MIN_SAMPLE:
        low, high = wilson(resp.k, resp.n)
        if high < 0.15:
            out.append(
                f"Taxa de resposta baixa ({resp.value:.0%}, IC até {high:.0%}). Hipóteses a testar: "
                "currículo pouco aderente às palavras-chave reais da vaga, ou mira em vagas de nota "
                "baixa. Compare a taxa por faixa de nota abaixo antes de concluir."
            )
        strong = [r for r in report.by_score if r.label.endswith(("forte", "boa")) and r.n >= 5]
        weak = [r for r in report.by_score if r.label.endswith(("parcial", "fraca")) and r.n >= 5]
        if strong and weak:
            s = sum(r.k for r in strong) / sum(r.n for r in strong)
            w = sum(r.k for r in weak) / sum(r.n for r in weak)
            if s > w:
                out.append(
                    f"Vagas de nota alta respondem mais ({s:.0%} vs {w:.0%}). Isso é correlação: "
                    "sugere priorizar notas ≥ 60, mas outros fatores (fonte, senioridade) podem explicar."
                )
            else:
                out.append(
                    "A nota ainda não separa bem quem responde. Hipótese: pesos desalinhados; "
                    "registre motivos de descarte para recalibrar."
                )
    rec = rates["técnica / recrutador"]
    if rec.n >= 5 and rec.value < 0.3:
        out.append(
            "Poucas conversas com recrutador avançam para a técnica. Hipótese: desalinhamento de "
            "pretensão salarial, senioridade ou narrativa; revise o pitch e as preferências."
        )
    tech = rates["ofertas / técnica"]
    if tech.n >= 5 and tech.value < 0.2:
        out.append(
            "Entrevistas técnicas raramente viram oferta. Hipótese: preparação técnica; compare as "
            "competências pedidas nessas vagas com as lacunas mais frequentes."
        )
    if not out:
        out.append(
            f"Sem conclusões ainda: os padrões só são apontados com pelo menos {MIN_SAMPLE} "
            "candidaturas por grupo, para não confundir ruído com sinal."
        )
    return out


def format_report(report: Report) -> str:
    lines = ["== Funil =="]
    lines += [f"  {k}: {v}" for k, v in report.counts.items()]
    lines.append("\n== Conversões (IC 95% de Wilson) ==")
    lines += [f"  {r.describe()}" for r in report.conversions]
    for title, rates in (
        ("Por fonte", report.by_source),
        ("Por faixa de nota", report.by_score),
        ("Por categoria de vaga", report.by_category),
    ):
        if rates:
            lines.append(f"\n== {title} ==")
            lines += [f"  {r.describe()}" for r in rates]
    lines.append("\n== Custos de IA ==")
    lines += [f"  {k}: {v}" for k, v in report.costs.items()]
    lines.append("\n== Leituras (hipóteses, não causas) ==")
    lines += [f"  - {i}" for i in report.insights]
    return "\n".join(lines)
