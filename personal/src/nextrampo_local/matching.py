"""Explainable 0–100 score, computed without any LLM.

Objective incompatibilities (blockers) are kept apart from gaps that transferable
experience may compensate. Unknown data never penalizes: its weight is left out and
the result carries a confidence value instead.
"""

from __future__ import annotations

from datetime import UTC, date, datetime

from .models import (
    Gap,
    JobPosting,
    JobRequirements,
    MarketPreference,
    MatchResult,
    Profile,
    ScoreComponent,
    TransferableAnalysis,
)
from .text import SENIORITY_ORDER, canonical_skill, norm, token_similarity

LABELS = [(80, "forte"), (60, "boa"), (40, "parcial"), (0, "fraca")]
LEVEL_ORDER = ["basic", "intermediate", "advanced", "fluent", "native"]
BLOCKED_CAP = 20
COMPENSABLE_CREDIT = {"strong": 0.6, "moderate": 0.4}
MIN_TEXT_FOR_SKILLS = 300  # chars; shorter texts (snippets) say too little to penalize
MIN_CONFIDENCE = 0.5
RELEVANCE_KEYS = {"must_have", "nice_to_have", "title"}
PERIOD_FACTOR = {"hour": 2080.0, "month": 12.0, "year": 1.0}


def candidate_skills(profile: Profile) -> set[str]:
    names = {canonical_skill(s.name).lower() for s in profile.skills}
    for exp in profile.experiences:
        for bullet in exp.bullets:
            names.update(s.lower() for s in bullet.skills)
    for project in profile.projects:
        names.update(s.lower() for s in project.skills)
    return names


def _month(value: str | None) -> date | None:
    if not value:
        return None
    parts = value.split("-")
    try:
        return date(int(parts[0]), int(parts[1]) if len(parts) > 1 else 1, 1)
    except (ValueError, IndexError):
        return None


def experience_years(profile: Profile, today: date | None = None) -> float | None:
    """Years of professional experience, merging overlapping periods."""
    today = today or datetime.now(UTC).date()
    spans = []
    for exp in profile.experiences:
        start = _month(exp.start)
        if not start:
            continue
        end = _month(exp.end) or today
        if end > start:
            spans.append((start, end))
    if not spans:
        return None
    spans.sort()
    total, (cur_start, cur_end) = 0, spans[0]
    for start, end in spans[1:]:
        if start <= cur_end:
            cur_end = max(cur_end, end)
        else:
            total += (cur_end - cur_start).days
            cur_start, cur_end = start, end
    total += (cur_end - cur_start).days
    return round(total / 365.25, 1)


def _market_for(job: JobPosting, req: JobRequirements, profile: Profile) -> MarketPreference | None:
    mode = job.work_mode or req.work_mode
    for market in profile.preferences.markets:
        if job.countries and set(job.countries) & set(market.countries):
            return market
        if market.code == "REMOTE_GLOBAL" and mode == "remote":
            return market
    return None


def _annual(value: float, period: str | None) -> float | None:
    factor = PERIOD_FACTOR.get(period or "")
    return value * factor if factor else None


def _label(score: int) -> str:
    return next(name for threshold, name in LABELS if score >= threshold)


def score_job(
    profile: Profile,
    job: JobPosting,
    req: JobRequirements,
    weights: dict[str, float],
    extractor: str,
    transferable: TransferableAnalysis | None = None,
    today: date | None = None,
) -> MatchResult:
    blockers: list[str] = []
    gaps: list[Gap] = []
    components: list[ScoreComponent] = []
    prefs, elig = profile.preferences, profile.eligibility
    have = candidate_skills(profile)
    text_norm = norm(f"{job.title} {job.company} {job.description_text}")

    # ---- objective filters
    if norm(job.company) in {norm(c) for c in prefs.excluded_companies}:
        blockers.append(f"Empresa excluída nas preferências: {job.company}.")
    for keyword in prefs.excluded_keywords:
        if norm(keyword) and f" {norm(keyword)} " in f" {text_norm} ":
            blockers.append(f'Contém termo excluído: "{keyword}".')
    for country in req.requires_work_authorization_in:
        if country not in elig.work_authorizations:
            blockers.append(f"Exige autorização de trabalho em {country}, que você não declarou.")
    if req.visa_sponsorship is False and elig.needs_visa_sponsorship:
        blockers.append("A vaga não oferece patrocínio de visto, e você precisa de um.")
    missing_regs = [
        r for r in req.required_registrations if r not in elig.professional_registrations
    ]
    if missing_regs:
        blockers.append(f"Exige registro profissional: {', '.join(missing_regs)}.")

    # ---- location / market
    market = _market_for(job, req, profile)
    mode = job.work_mode or req.work_mode
    loc_value, loc_detail = None, "Sem dados suficientes de local ou modalidade."
    if prefs.markets and job.countries and market is None and mode != "remote":
        blockers.append(f"Fora dos mercados selecionados ({', '.join(job.countries)}).")
        loc_value, loc_detail = 0.0, "País fora dos seus mercados."
    elif market is not None:
        if mode and mode not in market.work_modes:
            blockers.append(f"Modalidade {mode} não aceita no mercado {market.code}.")
            loc_value, loc_detail = 0.0, f"Modalidade {mode} recusada."
        elif mode == "onsite" and market.cities and not prefs.willing_to_relocate:
            cities = {norm(c) for c in market.cities}
            if any(c in norm(job.location) for c in cities):
                loc_value, loc_detail = 1.0, "Presencial em cidade aceita."
            else:
                blockers.append("Presencial fora das cidades aceitas, sem disposição a mudar.")
                loc_value, loc_detail = 0.0, "Cidade não aceita."
        else:
            loc_value = 1.0
            loc_detail = f"Compatível com o mercado {market.code}" + (
                f" ({mode})." if mode else "."
            )
            accepted = set(elig.work_authorizations).union(*(m.countries for m in prefs.markets))
            if mode == "remote" and job.countries and not set(job.countries) & accepted:
                loc_value = 0.5
                loc_detail = (
                    f"Remota, mas anunciada para {', '.join(job.countries)}; confirme se aceita "
                    "candidatos de onde você mora."
                )
        if (
            market.contract_types
            and job.employment_type
            and job.employment_type not in market.contract_types
        ):
            blockers.append(f"Tipo de contrato {job.employment_type} não aceito.")
    elif mode == "remote" and not prefs.markets:
        loc_value, loc_detail = 1.0, "Vaga remota."
    components.append(
        ScoreComponent(
            key="location",
            label="Local, modalidade e contrato",
            weight=weights["location"],
            value=loc_value,
            detail=loc_detail,
        )
    )

    # ---- must-have skills
    compensable = {}
    for item in transferable.items if transferable else []:
        credit = COMPENSABLE_CREDIT.get(item.strength)
        if credit:
            compensable[canonical_skill(item.gap).lower()] = (credit, item)
    if req.must_have:
        credits = []
        matched = []
        for r in req.must_have:
            name = r.name.lower()
            if name in have:
                credits.append(1.0)
                matched.append(r.name)
            elif name in compensable:
                credit, item = compensable[name]
                credits.append(credit)
                gaps.append(
                    Gap(
                        name=r.name,
                        kind="compensable",
                        note=f"{item.rationale} (fatos: {', '.join(item.supporting_fact_ids)})",
                    )
                )
            else:
                credits.append(0.0)
                gaps.append(Gap(name=r.name, kind="missing"))
        value = sum(credits) / len(credits)
        detail = f"Atende {len(matched)} de {len(req.must_have)} obrigatórios"
        missing = [g.name for g in gaps if g.kind == "missing"]
        if missing:
            detail += f"; faltam: {', '.join(missing)}"
        components.append(
            ScoreComponent(
                key="must_have",
                label="Requisitos obrigatórios",
                weight=weights["must_have"],
                value=value,
                detail=detail + ".",
            )
        )
    elif not req.nice_to_have and len(job.description_text or "") >= MIN_TEXT_FOR_SKILLS:
        # A full description that mentions none of your skills is evidence of low fit.
        components.append(
            ScoreComponent(
                key="must_have",
                label="Requisitos obrigatórios",
                weight=weights["must_have"],
                value=0.0,
                detail="Nenhuma das suas competências aparece na descrição.",
            )
        )
    else:
        components.append(
            ScoreComponent(
                key="must_have",
                label="Requisitos obrigatórios",
                weight=weights["must_have"],
                value=None,
                detail="Nenhum requisito obrigatório identificado.",
            )
        )

    # ---- nice-to-have
    if req.nice_to_have:
        hit = [r.name for r in req.nice_to_have if r.name.lower() in have]
        components.append(
            ScoreComponent(
                key="nice_to_have",
                label="Desejáveis",
                weight=weights["nice_to_have"],
                value=len(hit) / len(req.nice_to_have),
                detail=f"Atende {len(hit)} de {len(req.nice_to_have)} desejáveis"
                + (f" ({', '.join(hit)})." if hit else "."),
            )
        )
    else:
        components.append(
            ScoreComponent(
                key="nice_to_have",
                label="Desejáveis",
                weight=weights["nice_to_have"],
                value=None,
                detail="Nenhum desejável identificado.",
            )
        )

    # ---- experience and seniority
    years = experience_years(profile, today)
    parts, details = [], []
    if req.min_years_experience and years is not None:
        ratio = min(1.0, years / req.min_years_experience)
        parts.append(ratio)
        details.append(f"{years:g} de {req.min_years_experience:g} anos pedidos")
        shortfall = req.min_years_experience - years
        if 0 < shortfall <= 2:
            gaps.append(
                Gap(
                    name="anos de experiência",
                    kind="compensable",
                    note=f"Faltam {shortfall:.1f} anos; projetos e resultados podem compensar.",
                )
            )
        elif shortfall > 2:
            gaps.append(
                Gap(
                    name="anos de experiência", kind="missing", note=f"Faltam {shortfall:.1f} anos."
                )
            )
    level = req.seniority or job.seniority
    if level and prefs.seniority:
        if level in prefs.seniority:
            parts.append(1.0)
            details.append(f"senioridade {level} dentro do seu alvo")
        else:
            distance = (
                min(
                    abs(SENIORITY_ORDER.index(level) - SENIORITY_ORDER.index(s))
                    for s in prefs.seniority
                    if s in SENIORITY_ORDER
                )
                if level in SENIORITY_ORDER
                else 2
            )
            parts.append(max(0.0, 1 - 0.5 * distance))
            details.append(f"senioridade {level} fora do seu alvo")
    components.append(
        ScoreComponent(
            key="experience",
            label="Experiência e senioridade",
            weight=weights["experience"],
            value=sum(parts) / len(parts) if parts else None,
            detail=("; ".join(details) + ".") if details else "Sem dados de anos ou senioridade.",
        )
    )

    # ---- title
    if prefs.target_titles:
        best = max(token_similarity(job.title, t) for t in prefs.target_titles)
        value = min(1.0, best * 1.5)
        components.append(
            ScoreComponent(
                key="title",
                label="Aderência do cargo",
                weight=weights["title"],
                value=value,
                detail=f"Semelhança com seus cargos-alvo: {best:.0%}.",
            )
        )
    else:
        components.append(
            ScoreComponent(
                key="title",
                label="Aderência do cargo",
                weight=weights["title"],
                value=None,
                detail="Defina cargos-alvo nas preferências.",
            )
        )

    # ---- languages
    if req.languages:
        spoken = {lang.code: lang.level for lang in profile.languages}
        met = 0.0
        notes = []
        for lr in req.languages:
            mine = spoken.get(lr.code)
            if mine is None:
                notes.append(f"{lr.code} não declarado")
                if lr.required:
                    blockers.append(f"Idioma obrigatório não declarado no perfil: {lr.code}.")
                continue
            need = LEVEL_ORDER.index(lr.level) if lr.level in LEVEL_ORDER else 0
            got = LEVEL_ORDER.index(mine) if mine in LEVEL_ORDER else 0
            if got >= need:
                met += 1
            else:
                met += 0.5
                gaps.append(
                    Gap(
                        name=f"idioma {lr.code}",
                        kind="compensable",
                        note=f"Pede {lr.level}, você declarou {mine}.",
                    )
                )
        components.append(
            ScoreComponent(
                key="languages",
                label="Idiomas",
                weight=weights["languages"],
                value=met / len(req.languages),
                detail="Idiomas atendidos" + (f" ({'; '.join(notes)})." if notes else "."),
            )
        )
    else:
        components.append(
            ScoreComponent(
                key="languages",
                label="Idiomas",
                weight=weights["languages"],
                value=None,
                detail="Nenhum idioma exigido explicitamente.",
            )
        )

    # ---- salary
    sal_value, sal_detail = None, "Faixa salarial não informada."
    if market and market.salary_min and (job.salary_max or job.salary_min):
        if job.salary_currency and market.currency and job.salary_currency != market.currency:
            sal_detail = f"Salário em {job.salary_currency}: não comparado com {market.currency}."
        else:
            top = _annual(job.salary_max or job.salary_min, job.salary_period)
            wanted = _annual(market.salary_min, market.salary_period)
            if top is None or wanted is None:
                sal_detail = "Período do salário desconhecido: não comparado."
            elif top >= wanted:
                sal_value, sal_detail = 1.0, "Faixa atinge sua pretensão."
            else:
                blockers.append("Teto salarial abaixo da sua pretensão mínima.")
                sal_value, sal_detail = 0.0, "Teto abaixo da sua pretensão."
    components.append(
        ScoreComponent(
            key="salary",
            label="Salário",
            weight=weights["salary"],
            value=sal_value,
            detail=sal_detail,
        )
    )

    # ---- total
    known = [c for c in components if c.value is not None]
    total_weight = sum(c.weight for c in components) or 1.0
    known_weight = sum(c.weight for c in known)
    # Conditions (location, experience, languages, salary) only count in proportion to how
    # relevant the job is (skills and title): a perfect location does not make a
    # copywriter job relevant to a backend developer.
    rel = [c for c in known if c.key in RELEVANCE_KEYS]
    rel_weight = sum(c.weight for c in rel)
    relevance = sum(c.weight * c.value for c in rel) / rel_weight if rel_weight else None
    factor = 1.0 if relevance is None else relevance
    points = sum(c.weight * c.value * (1 if c.key in RELEVANCE_KEYS else factor) for c in known)
    raw = points / known_weight if known_weight else 0.0
    score = round(100 * raw)
    confidence = round(known_weight / total_weight, 2)
    if blockers:
        score = min(score, BLOCKED_CAP)
        label = "incompatível"
    elif confidence < MIN_CONFIDENCE:
        label = "incerta"  # too little known to call it strong or weak
    else:
        label = _label(score)
    if req.suspicious_instructions:
        blockers_note = "Atenção: a descrição contém instruções suspeitas dirigidas a IA."
        gaps.append(Gap(name="conteúdo suspeito", kind="missing", note=blockers_note))
    return MatchResult(
        score=score,
        confidence=confidence,
        relevance=None if relevance is None else round(relevance, 2),
        label=label,
        components=components,
        blockers=blockers,
        gaps=gaps,
        extractor=extractor,
    )


def explain(result: MatchResult) -> str:
    lines = [f"Nota {result.score}/100 ({result.label}), confiança {result.confidence:.0%}."]
    if result.relevance is not None and result.relevance < 1:
        lines.append(
            f"  Aderência técnica {result.relevance:.0%}: local, experiência, idiomas e salário "
            "contam nessa proporção."
        )
    for b in result.blockers:
        lines.append(f"  [bloqueio] {b}")
    for c in result.components:
        shown = "?" if c.value is None else f"{c.value * 100:.0f}%"
        lines.append(f"  - {c.label} (peso {c.weight:g}): {shown} — {c.detail}")
    for g in result.gaps:
        kind = "compensável" if g.kind == "compensable" else "lacuna"
        lines.append(f"  [{kind}] {g.name}" + (f": {g.note}" if g.note else ""))
    lines.append(f"  Fonte dos requisitos: {result.extractor}.")
    return "\n".join(lines)
