"""Command-line interface: `nextrampo <comando>`. Run `nextrampo --help`."""

from __future__ import annotations

import argparse
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import webbrowser
from pathlib import Path

from pydantic import ValidationError

from . import analytics, applications, db, documents, jobs, profile, ranking
from .config import ensure_home, load_settings
from .llm import LLMError, LLMGateway, build_provider
from .matching import explain
from .models import Contact, Profile


class Context:
    def __init__(self) -> None:
        home = ensure_home()
        self.settings = load_settings(home)
        self.conn = db.connect(self.settings.db_path)
        provider = None
        try:
            provider = build_provider(self.settings)
        except LLMError as exc:
            print(f"Aviso: {exc} Seguindo sem IA.", file=sys.stderr)
        contact = profile.load_contact(self.conn)
        self.gateway = LLMGateway(
            self.conn, self.settings, provider, profile.contact_terms(contact)
        )


def _print_table(rows: list[list[str]], headers: list[str]) -> None:
    widths = [len(h) for h in headers]
    for row in rows:
        widths = [max(w, len(str(c))) for w, c in zip(widths, row, strict=True)]
    line = "  ".join(h.ljust(w) for h, w in zip(headers, widths, strict=True))
    print(line)
    print("-" * len(line))
    for row in rows:
        print("  ".join(str(c).ljust(w) for c, w in zip(row, widths, strict=True)))


def _edit_json(initial: dict) -> dict:
    editor = os.environ.get("EDITOR") or shutil.which("nano") or shutil.which("vi")
    if not editor:
        raise SystemExit("Defina a variável EDITOR ou use 'profile load <arquivo.json>'.")
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as fh:
        json.dump(initial, fh, ensure_ascii=False, indent=2)
        path = fh.name
    try:
        os.chmod(path, 0o600)
        subprocess.run([*shlex.split(editor), path], check=True)  # EDITOR may hold args
        return json.loads(Path(path).read_text(encoding="utf-8"))
    finally:
        os.unlink(path)


# --------------------------------------------------------------------------- profile


def cmd_init(ctx: Context, args: argparse.Namespace) -> None:
    print(f"Pasta de dados: {ctx.settings.home}")
    print(f"Configuração:   {ctx.settings.config_path}")
    print("Próximo passo: nextrampo profile import <seu-cv.pdf>")


def cmd_profile_import(ctx: Context, args: argparse.Namespace) -> None:
    version, prof, method = profile.import_resume(
        ctx.conn, ctx.gateway, Path(args.file), use_llm=not args.no_llm
    )
    print(f"Perfil v{version} criado ({method}).")
    print(
        f"  {len(prof.experiences)} experiências, {len(prof.skills)} competências, "
        f"{len(prof.projects)} projetos."
    )
    print("Revise e complete preferências e elegibilidade: nextrampo profile edit")


def cmd_profile_show(ctx: Context, args: argparse.Namespace) -> None:
    version, prof = profile.require_profile(ctx.conn)
    if args.json:
        print(prof.model_dump_json(indent=2))
        return
    print(f"Perfil v{version}: {prof.headline or '(sem título)'}")
    for exp in prof.experiences:
        print(
            f"  [{exp.id}] {exp.title} — {exp.company} ({exp.start or '?'} – {exp.end or 'atual'})"
        )
    print("  Competências: " + ", ".join(s.name for s in prof.skills))
    print("  Mercados: " + (", ".join(m.code for m in prof.preferences.markets) or "nenhum"))
    print("  Cargos-alvo: " + (", ".join(prof.preferences.target_titles) or "nenhum"))


def cmd_profile_edit(ctx: Context, args: argparse.Namespace) -> None:
    if args.contact:
        data = _edit_json(profile.load_contact(ctx.conn).model_dump())
        profile.save_contact(ctx.conn, Contact.model_validate(data))
        print("Contato atualizado (não é enviado à IA).")
        return
    found = profile.current_profile(ctx.conn)
    data = _edit_json((found[1] if found else profile.TEMPLATE).model_dump())
    try:
        version = profile.save_profile(ctx.conn, Profile.model_validate(data), source="edit")
    except ValidationError as exc:
        raise SystemExit(f"Perfil inválido, nada foi salvo:\n{exc}") from exc
    print(f"Perfil v{version} salvo.")


def cmd_profile_template(ctx: Context, args: argparse.Namespace) -> None:
    Path(args.path).write_text(profile.TEMPLATE.model_dump_json(indent=2), encoding="utf-8")
    print(f"Modelo salvo em {args.path}. Edite e rode: nextrampo profile load {args.path}")


def cmd_profile_load(ctx: Context, args: argparse.Namespace) -> None:
    try:
        prof = Profile.model_validate_json(Path(args.path).read_text(encoding="utf-8"))
    except ValidationError as exc:
        raise SystemExit(f"Perfil inválido:\n{exc}") from exc
    version = profile.save_profile(ctx.conn, prof, source=f"load:{Path(args.path).name}")
    print(f"Perfil v{version} salvo.")


# --------------------------------------------------------------------------- sources & jobs


def _parse_pairs(pairs: list[str]) -> dict:
    config: dict = {}
    for pair in pairs:
        if "=" not in pair:
            raise SystemExit(f"Use chave=valor (recebido: {pair}).")
        key, value = pair.split("=", 1)
        config[key.strip()] = int(value) if value.isdigit() else value
    return config


def cmd_source_add(ctx: Context, args: argparse.Namespace) -> None:
    try:
        jobs.add_source(ctx.conn, args.kind, args.name, _parse_pairs(args.config))
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    print(f"Fonte '{args.name}' ({args.kind}) adicionada. Rode: nextrampo sync")


def cmd_source_list(ctx: Context, args: argparse.Namespace) -> None:
    rows = [
        [
            r["name"],
            r["kind"],
            "sim" if r["enabled"] else "não",
            r["last_sync_at"] or "-",
            r["last_status"] or "-",
        ]
        for r in jobs.list_sources(ctx.conn)
    ]
    _print_table(rows, ["nome", "tipo", "ativa", "última sync", "status"])


def cmd_source_remove(ctx: Context, args: argparse.Namespace) -> None:
    print("Removida." if jobs.remove_source(ctx.conn, args.name) else "Fonte não encontrada.")


def cmd_source_toggle(ctx: Context, args: argparse.Namespace) -> None:
    ok = jobs.set_source_enabled(ctx.conn, args.name, args.action == "enable")
    print("Atualizada." if ok else "Fonte não encontrada.")


def _sync(ctx: Context, names: list[str] | None, force: bool) -> None:
    from .sources import PoliteClient

    with PoliteClient() as http:
        reports = jobs.sync_sources(ctx.conn, http, names, force)
    for r in reports:
        if r.skipped:
            print(f"  {r.name}: pulada ({r.skipped})")
        elif r.error:
            print(f"  {r.name}: erro — {r.error}")
        else:
            note = f" [{r.attribution}]" if r.attribution else ""
            print(f"  {r.name}: {r.fetched} vagas, {r.created} novas, {r.closed} encerradas{note}")


def cmd_sync(ctx: Context, args: argparse.Namespace) -> None:
    _sync(ctx, args.source, args.force)


def cmd_job_add(ctx: Context, args: argparse.Namespace) -> None:
    from .sources import PoliteClient, SourceError
    from .sources.jsonld import fetch_jobposting_url
    from .sources.manual import manual_posting

    if args.file:
        if not (args.title and args.company):
            raise SystemExit("Com --file, informe também --title e --company.")
        text = Path(args.file).read_text(encoding="utf-8")
        posting = manual_posting(args.title, args.company, text, args.url, args.location)
    elif args.url:
        try:
            with PoliteClient() as http:
                posting = fetch_jobposting_url(args.url, http)
        except SourceError as exc:
            raise SystemExit(str(exc)) from exc
    else:
        raise SystemExit("Informe --url ou --file.")
    job_id, created = jobs.add_manual(ctx.conn, posting)
    print(
        f"Vaga {job_id} {'adicionada' if created else 'atualizada'}: {posting.title} — "
        f"{posting.company}"
    )
    ranking.rank_jobs(ctx.conn, ctx.gateway, use_llm=not args.no_llm, job_ids=[job_id])
    match = ranking.current_match(ctx.conn, job_id)
    if match:
        print(explain(match))


def cmd_job_list(ctx: Context, args: argparse.Namespace) -> None:
    hidden = set() if args.all else applications.discarded_ids(ctx.conn)
    rows = ctx.conn.execute(
        "SELECT j.id, j.title, j.company, j.work_mode, j.source, j.attribution, m.score, m.label "
        "FROM jobs j LEFT JOIN matches m ON m.job_id = j.id AND m.profile_version = "
        "(SELECT id FROM profile_versions WHERE is_current = 1) "
        "WHERE j.duplicate_of IS NULL AND (? = 1 OR j.status = 'open') "
        "ORDER BY COALESCE(m.score, -1) DESC, j.id DESC",
        (int(args.all),),
    ).fetchall()
    out = []
    for r in rows:
        if r["id"] in hidden or (r["score"] or 0) < args.min_score:
            continue
        out.append(
            [
                r["id"],
                r["score"] if r["score"] is not None else "-",
                r["label"] or "-",
                r["title"][:48],
                r["company"][:24],
                r["work_mode"] or "-",
                r["source"] + (" *" if r["attribution"] else ""),
            ]
        )
        if len(out) >= args.limit:
            break
    _print_table(out, ["id", "nota", "rótulo", "cargo", "empresa", "modo", "fonte"])
    if any(r["attribution"] for r in rows):
        print("* Fonte com atribuição obrigatória (ex.: Jobs by Adzuna, Remotive).")


def cmd_job_show(ctx: Context, args: argparse.Namespace) -> None:
    row = jobs.get_job(ctx.conn, args.id)
    print(f"[{row['id']}] {row['title']} — {row['company']}")
    print(
        f"  Local: {row['location'] or '-'} | Modalidade: {row['work_mode'] or '-'} | "
        f"Status: {row['status']}"
    )
    if row["salary_min"] or row["salary_max"]:
        print(
            f"  Salário: {row['salary_min'] or '?'}–{row['salary_max'] or '?'} "
            f"{row['salary_currency'] or ''}/{row['salary_period'] or '?'}"
        )
    print(f"  Link: {row['apply_url'] or row['url']}")
    if row["attribution"]:
        print(f"  Fonte: {row['attribution']}")
    match = ranking.current_match(ctx.conn, args.id)
    print(explain(match) if match else "  Sem nota ainda: rode nextrampo match")
    if args.full:
        print("\n" + (row["description_text"] or ""))


def cmd_job_interested(ctx: Context, args: argparse.Namespace) -> None:
    applications.mark_interested(ctx.conn, args.id)
    print("Marcada como interessante. Próximo: nextrampo apply prepare", args.id)


def cmd_job_discard(ctx: Context, args: argparse.Namespace) -> None:
    applications.discard(ctx.conn, args.id, args.reason)
    print("Descartada. O motivo ajuda a calibrar filtros e pesos.")


def cmd_match(ctx: Context, args: argparse.Namespace) -> None:
    report = ranking.rank_jobs(
        ctx.conn, ctx.gateway, use_llm=not args.no_llm, job_ids=[args.job] if args.job else None
    )
    print(f"{report.scored} vagas pontuadas; {report.llm_analyzed} analisadas pela IA.")
    if report.llm_skipped_reason:
        print(f"  IA: {report.llm_skipped_reason}")


def cmd_gaps(ctx: Context, args: argparse.Namespace) -> None:
    try:
        analysis = ranking.analyze_transferable(ctx.conn, ctx.gateway, args.id)
    except LLMError as exc:
        raise SystemExit(f"IA indisponível: {exc}") from exc
    if not analysis.items:
        print("Nenhuma competência transferível com lastro nos seus fatos.")
    for item in analysis.items:
        print(
            f"  {item.gap}: {item.strength} — {item.rationale} ({', '.join(item.supporting_fact_ids)})"
        )
    match = ranking.current_match(ctx.conn, args.id)
    if match:
        print(explain(match))


def _print_doc(result: documents.GeneratedDocument, label: str) -> None:
    print(f"{label} gerado ({result.generator}):")
    for kind, path in result.paths.items():
        print(f"  {kind}: {path}")
    for err in result.validation.errors:
        print(f"  [erro] {err}")
    for warn in result.validation.warnings:
        print(f"  [aviso] {warn}")


def cmd_resume(ctx: Context, args: argparse.Namespace) -> None:
    result = documents.generate_resume(
        ctx.conn, ctx.gateway, args.id, ctx.settings.out_dir, use_llm=not args.no_llm
    )
    _print_doc(result, "Currículo")
    if args.diff:
        print(result.diff or "(sem diferenças em relação ao original)")


def cmd_letter(ctx: Context, args: argparse.Namespace) -> None:
    result = documents.generate_letter(
        ctx.conn, ctx.gateway, args.id, ctx.settings.out_dir, use_llm=not args.no_llm
    )
    _print_doc(result, "Carta")


# --------------------------------------------------------------------------- applications


def cmd_apply(ctx: Context, args: argparse.Namespace) -> None:
    try:
        if args.action == "prepare":
            resume, letter = applications.prepare(
                ctx.conn, ctx.gateway, args.id, ctx.settings.out_dir, use_llm=not args.no_llm
            )
            _print_doc(resume, "Currículo")
            _print_doc(letter, "Carta")
            print(
                "\nRevise os arquivos e o diff. Se estiver tudo certo: nextrampo apply approve",
                args.id,
            )
        elif args.action == "approve":
            applications.approve(ctx.conn, args.id)
            print("Documentos aprovados. Para registrar o envio: nextrampo apply submit", args.id)
        elif args.action == "submit":
            job = jobs.get_job(ctx.conn, args.id)
            confirmed = args.yes
            if not confirmed:
                answer = input(
                    f"Você vai se candidatar a '{job['title']}' na {job['company']} pela página "
                    "oficial, usando os documentos aprovados. Confirmar? [s/N] "
                )
                confirmed = answer.strip().lower() in {"s", "sim", "y", "yes"}
            url = applications.submit(
                ctx.conn, args.id, confirmed, ctx.settings.applications_daily_limit
            )
            print(f"Registrada como enviada. Página oficial: {url}")
            if not args.no_browser:
                webbrowser.open(url)
        elif args.action == "status":
            applications.set_status(ctx.conn, args.id, args.status, args.note)
            print(f"Status atualizado: {applications.STATUS_LABELS.get(args.status, args.status)}.")
    except applications.WorkflowError as exc:
        raise SystemExit(str(exc)) from exc


def cmd_apply_list(ctx: Context, args: argparse.Namespace) -> None:
    applications.mark_stale_as_no_response(ctx.conn)
    rows = [
        [
            r["job_id"],
            applications.STATUS_LABELS.get(r["status"], r["status"]),
            r["title"][:48],
            r["company"][:24],
            (r["applied_at"] or "-")[:10],
        ]
        for r in applications.list_applications(ctx.conn)
    ]
    _print_table(rows, ["vaga", "status", "cargo", "empresa", "enviada em"])


def cmd_report(ctx: Context, args: argparse.Namespace) -> None:
    applications.mark_stale_as_no_response(ctx.conn)
    print(analytics.format_report(analytics.build_report(ctx.conn)))


def cmd_daily(ctx: Context, args: argparse.Namespace) -> None:
    print("Sincronizando fontes…")
    _sync(ctx, None, False)
    report = ranking.rank_jobs(ctx.conn, ctx.gateway, use_llm=not args.no_llm)
    print(f"{report.scored} vagas pontuadas; {report.llm_analyzed} analisadas pela IA.")
    cmd_job_list(ctx, argparse.Namespace(all=False, min_score=args.min_score, limit=args.limit))


def cmd_data(ctx: Context, args: argparse.Namespace) -> None:
    from .privacy import export_data, purge_data

    if args.action == "export":
        path = export_data(ctx.conn, ctx.settings, Path(args.path or "nextrampo-export.zip"))
        print(f"Exportado para {path}. O arquivo contém dados pessoais: guarde com cuidado.")
        return
    if not args.yes:
        answer = input(f"Apagar TODOS os dados em {ctx.settings.home}? Digite 'apagar': ")
        if answer.strip() != "apagar":
            print("Nada foi apagado.")
            return
    ctx.conn.close()
    purge_data(ctx.settings)
    print("Todos os dados locais foram apagados.")


# --------------------------------------------------------------------------- parser


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="nextrampo",
        description="Assistente local de busca, análise e acompanhamento de candidaturas.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("init", help="cria a pasta de dados e a configuração").set_defaults(
        func=cmd_init
    )

    p = sub.add_parser("profile", help="perfil profissional")
    psub = p.add_subparsers(dest="action", required=True)
    x = psub.add_parser("import", help="importa um currículo (PDF, DOCX, TXT, MD)")
    x.add_argument("file")
    x.add_argument("--no-llm", action="store_true")
    x.set_defaults(func=cmd_profile_import)
    x = psub.add_parser("show")
    x.add_argument("--json", action="store_true")
    x.set_defaults(func=cmd_profile_show)
    x = psub.add_parser("edit", help="edita o perfil (ou o contato) no seu editor")
    x.add_argument("--contact", action="store_true")
    x.set_defaults(func=cmd_profile_edit)
    x = psub.add_parser("template", help="salva um perfil de exemplo em JSON")
    x.add_argument("path")
    x.set_defaults(func=cmd_profile_template)
    x = psub.add_parser("load", help="carrega um perfil a partir de um JSON")
    x.add_argument("path")
    x.set_defaults(func=cmd_profile_load)

    p = sub.add_parser("source", help="fontes de vagas autorizadas")
    ssub = p.add_subparsers(dest="action", required=True)
    x = ssub.add_parser("add", help="ex.: source add greenhouse acme board_token=acme")
    x.add_argument("kind", choices=["greenhouse", "lever", "ashby", "adzuna", "remotive"])
    x.add_argument("name")
    x.add_argument("config", nargs="*", help="pares chave=valor")
    x.set_defaults(func=cmd_source_add)
    ssub.add_parser("list").set_defaults(func=cmd_source_list)
    x = ssub.add_parser("remove")
    x.add_argument("name")
    x.set_defaults(func=cmd_source_remove)
    for action in ("enable", "disable"):
        x = ssub.add_parser(action)
        x.add_argument("name")
        x.set_defaults(func=cmd_source_toggle, action=action)

    x = sub.add_parser("sync", help="busca vagas novas nas fontes")
    x.add_argument("--source", action="append")
    x.add_argument("--force", action="store_true", help="ignora o intervalo mínimo da fonte")
    x.set_defaults(func=cmd_sync)

    p = sub.add_parser("job", help="vagas")
    jsub = p.add_subparsers(dest="action", required=True)
    x = jsub.add_parser("add", help="importa uma vaga por URL (JSON-LD) ou texto colado")
    x.add_argument("--url")
    x.add_argument("--file", help="arquivo .txt com a descrição colada")
    x.add_argument("--title")
    x.add_argument("--company")
    x.add_argument("--location")
    x.add_argument("--no-llm", action="store_true")
    x.set_defaults(func=cmd_job_add)
    x = jsub.add_parser("list")
    x.add_argument("--min-score", type=int, default=0)
    x.add_argument("--limit", type=int, default=30)
    x.add_argument("--all", action="store_true", help="inclui descartadas e encerradas")
    x.set_defaults(func=cmd_job_list)
    x = jsub.add_parser("show")
    x.add_argument("id", type=int)
    x.add_argument("--full", action="store_true", help="mostra a descrição completa")
    x.set_defaults(func=cmd_job_show)
    x = jsub.add_parser("interested")
    x.add_argument("id", type=int)
    x.set_defaults(func=cmd_job_interested)
    x = jsub.add_parser("discard")
    x.add_argument("id", type=int)
    x.add_argument("--reason")
    x.set_defaults(func=cmd_job_discard)

    x = sub.add_parser("match", help="calcula as notas de compatibilidade")
    x.add_argument("--no-llm", action="store_true")
    x.add_argument("--job", type=int)
    x.set_defaults(func=cmd_match)
    x = sub.add_parser("gaps", help="IA busca competências transferíveis para as lacunas")
    x.add_argument("id", type=int)
    x.set_defaults(func=cmd_gaps)
    x = sub.add_parser("resume", help="gera o currículo personalizado")
    x.add_argument("id", type=int)
    x.add_argument("--no-llm", action="store_true")
    x.add_argument("--diff", action="store_true", help="mostra o diff com o original")
    x.set_defaults(func=cmd_resume)
    x = sub.add_parser("letter", help="gera a carta de apresentação")
    x.add_argument("id", type=int)
    x.add_argument("--no-llm", action="store_true")
    x.set_defaults(func=cmd_letter)

    p = sub.add_parser("apply", help="fluxo de candidatura assistida")
    asub = p.add_subparsers(dest="action", required=True)
    x = asub.add_parser("prepare")
    x.add_argument("id", type=int)
    x.add_argument("--no-llm", action="store_true")
    x.set_defaults(func=cmd_apply)
    x = asub.add_parser("approve")
    x.add_argument("id", type=int)
    x.set_defaults(func=cmd_apply)
    x = asub.add_parser("submit", help="registra o envio feito por você na página oficial")
    x.add_argument("id", type=int)
    x.add_argument("--yes", action="store_true", help="confirma sem perguntar")
    x.add_argument("--no-browser", action="store_true")
    x.set_defaults(func=cmd_apply)
    x = asub.add_parser("status")
    x.add_argument("id", type=int)
    x.add_argument("status", choices=[s for s in applications.STATES if s != "applied"])
    x.add_argument("--note")
    x.set_defaults(func=cmd_apply)
    asub.add_parser("list").set_defaults(func=cmd_apply_list)

    sub.add_parser("report", help="funil, conversões e custos").set_defaults(func=cmd_report)
    x = sub.add_parser("daily", help="sincroniza, pontua e mostra as melhores vagas")
    x.add_argument("--no-llm", action="store_true")
    x.add_argument("--min-score", type=int, default=40)
    x.add_argument("--limit", type=int, default=15)
    x.set_defaults(func=cmd_daily)

    p = sub.add_parser("data", help="exportar ou apagar seus dados")
    dsub = p.add_subparsers(dest="action", required=True)
    x = dsub.add_parser("export")
    x.add_argument("path", nargs="?")
    x.set_defaults(func=cmd_data)
    x = dsub.add_parser("purge")
    x.add_argument("--yes", action="store_true")
    x.set_defaults(func=cmd_data)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    ctx = Context()
    try:
        args.func(ctx, args)
    except (ValueError, LLMError) as exc:
        print(f"Erro: {exc}", file=sys.stderr)
        return 1
    finally:
        try:
            ctx.conn.close()
        except Exception:  # noqa: BLE001, S110
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
