# NexTrampo Local

Assistente **local e pessoal** de busca, análise e acompanhamento de candidaturas. Roda no seu
computador, guarda tudo em uma pasta privada e funciona **com ou sem IA**.

Ele busca vagas em fontes autorizadas, elimina duplicatas, dá uma nota explicável de 0 a 100,
gera currículo e carta **sem inventar fatos**, prepara a candidatura para você enviar pela página
oficial e mede o seu funil de conversão.

> Nada é enviado automaticamente. O envio é sempre feito por você, na página oficial da vaga.

## Instalação

Requisitos: Python 3.11+ e [uv](https://docs.astral.sh/uv/).

```bash
cd personal
uv sync                      # sem IA
uv sync --extra anthropic    # com a API da Anthropic (opcional)
uv run nextrampo init
```

`init` cria a pasta de dados `~/.nextrampo/` (permissão 700) com o banco SQLite, a configuração
`config.toml` e a pasta `out/` dos documentos gerados. Para usar outra pasta, defina
`NEXTRAMPO_HOME`.

### IA (opcional)

Edite `~/.nextrampo/config.toml`:

| `llm.provider` | O que faz | Custo |
| --- | --- | --- |
| `none` (padrão) | Só regras determinísticas. Tudo funciona, com menos qualidade de texto. | Zero |
| `anthropic` | API da Anthropic. Exige `ANTHROPIC_API_KEY` no ambiente. | Pago por uso, com teto mensal |
| `ollama` | Modelo local via [Ollama](https://ollama.com) (ex.: `model = "qwen2.5:7b"`). | Zero de API |

- O modelo padrão é `claude-opus-5-5`. Você pode trocar o modelo por tarefa em `[llm.task_models]`
  (ex.: `extract_requirements = "claude-haiku-5-5"` para baratear a extração).
- `monthly_budget_usd` é um teto rígido: ao atingi-lo, o sistema volta ao modo determinístico.
- Com modelos que suportam, as chamadas à Anthropic ativam o *fallback* de recusa do servidor
  (beta `server-side-fallback-2026-07-01`). Se preferir não usar, remova o modelo da lista
  `_FALLBACK_MODELS` em `src/nextrampo_local/llm/anthropic_provider.py`.
- Seus dados de contato **nunca** vão para a IA: o gateway bloqueia a chamada se encontrar seu
  e-mail, telefone ou nome no conteúdo.

## Uso rápido

```bash
# 1. Perfil (fonte da verdade): importe o CV e revise
uv run nextrampo profile import ~/Documentos/cv.pdf
uv run nextrampo profile edit            # abre o JSON no seu $EDITOR
uv run nextrampo profile edit --contact  # nome, e-mail, telefone (ficam só locais)

# 2. Fontes autorizadas
uv run nextrampo source add greenhouse gitlab board_token=gitlab
uv run nextrampo source add lever palantir site=palantir
uv run nextrampo source add adzuna adzuna-br country=br "what=desenvolvedor python" "where=São Paulo"
uv run nextrampo source add remotive remotive-python search=python

# 3. Rotina diária: sincroniza, pontua e mostra as melhores
uv run nextrampo daily

# 4. Analise e decida
uv run nextrampo job show 42             # nota, bloqueios, lacunas e motivos
uv run nextrampo gaps 42                 # (IA) competências transferíveis para as lacunas
uv run nextrampo job discard 17 --reason "salário baixo"

# 5. Candidatura assistida
uv run nextrampo apply prepare 42        # currículo + carta (PDF, DOCX, MD) + diff
uv run nextrampo apply approve 42        # você revisou e aprovou
uv run nextrampo apply submit 42         # confirma, registra e abre a página oficial
uv run nextrampo apply status 42 recruiter_screen --note "ligação na terça"

# 6. Resultados
uv run nextrampo report                  # funil, conversões com IC 95%, custos de IA
```

Vagas de sites sem API autorizada (LinkedIn, Indeed, Gupy) entram só manualmente, colando o texto:

```bash
uv run nextrampo job add --file vaga.txt --title "Backend Python" --company "Empresa" --location "São Paulo"
```

`job add --url` lê páginas de carreira com dados estruturados schema.org `JobPosting`, respeitando
o `robots.txt`, e recusa domínios cujos termos proíbem acesso automatizado.

## Comandos

| Comando | Função |
| --- | --- |
| `init` | Cria a pasta de dados e a configuração |
| `profile import/show/edit/template/load` | Perfil profissional e contato |
| `source add/list/remove/enable/disable` | Fontes de vagas |
| `sync [--source N] [--force]` | Busca vagas, respeitando o intervalo mínimo de cada fonte |
| `job add/list/show/interested/discard` | Vagas e triagem |
| `match [--no-llm] [--job ID]` | Recalcula as notas |
| `gaps ID` | IA sugere competências transferíveis, sempre citando fatos do perfil |
| `resume ID [--diff]` / `letter ID` | Currículo / carta personalizados |
| `apply prepare/approve/submit/status/list` | Fluxo de candidatura |
| `report` | Funil, conversões e custos |
| `daily` | `sync` + `match` + melhores vagas |
| `data export [arquivo.zip]` / `data purge` | Exportar ou apagar todos os seus dados |

## Como funciona

1. **Perfil.** Documento JSON versionado (Pydantic) em que cada fato tem um ID (`exp-1-b2`,
   `skill-3`...). O contato fica em outra tabela.
2. **Vagas.** Conectores das APIs públicas oficiais (Greenhouse, Lever, Ashby, Adzuna, Remotive)
   normalizam tudo para `JobPosting`. Deduplicação por ID, URL canônica e impressão digital
   (empresa + cargo + local); a fonte oficial da empresa tem preferência sobre agregadores.
   Vaga ausente de um quadro completo por 2 sincronizações vira `closed`; `validThrough` vencido
   vira `expired`.
3. **Requisitos.** Primeiro uma heurística gratuita (seções "Requisitos"/"Diferenciais",
   anos, idiomas, autorização de trabalho, registros profissionais). A IA só analisa as vagas de
   maior pré-nota, até `llm_daily_limit` por dia, com cache por conteúdo. Todo requisito precisa
   de uma **citação literal** da vaga, senão é descartado.
4. **Nota (sem IA).** Pesos configuráveis: obrigatórios 35, experiência 20, desejáveis 10,
   cargo 10, idiomas 10, local 10, salário 5. Local, experiência, idiomas e salário contam na
   proporção da aderência técnica. **Bloqueios objetivos** (autorização de trabalho, idioma
   obrigatório, modalidade, salário abaixo do mínimo, registro profissional) rotulam a vaga como
   `incompatível`. **Lacunas compensáveis** recebem crédito parcial. Dado ausente não penaliza:
   reduz a confiança, e notas com confiança abaixo de 50% saem como `incerta`.
5. **Documentos.** A IA devolve um *plano* (seleção, ordem, reescrita) em que cada item cita IDs de
   fatos. O validador rejeita IDs inexistentes, itens sem fato citado, números ausentes dos fatos
   citados, competências que você não tem e clichês. Empresa, cargo e datas vêm direto do perfil.
   Se a IA falhar duas vezes, vale o plano determinístico (só seleção e ordem, texto original).
   Sem IA, os documentos saem no idioma do seu perfil.
6. **Candidatura.** `interested → preparing → ready → applied → recruiter_screen → technical →
   final → offer → accepted`, com `rejected`, `withdrawn`, `declined` e `no_response` (sem
   resposta em 21 dias). Só `apply submit` registra o envio, e apenas com documentos aprovados,
   confirmação explícita e dentro do limite diário.
7. **Métricas.** Toda taxa vem com intervalo de confiança de Wilson (95%). As leituras só aparecem
   com amostra mínima e são apresentadas como hipóteses, não como causas.

## Segurança e privacidade

- Pasta de dados com permissão 700 e banco com 600. Chaves de API só por variável de ambiente.
- O texto das vagas é tratado como dado não confiável: delimitado no prompt, sem ferramentas para
  a IA, saída validada por schema, citação literal obrigatória e nota calculada fora da IA.
  Instruções suspeitas na vaga são sinalizadas.
- `data export` gera um ZIP com tudo; `data purge` apaga tudo.

## Termos das fontes

| Fonte | Observação |
| --- | --- |
| Greenhouse, Lever, Ashby | APIs públicas de vagas, por empresa. O envio de candidaturas por API é exclusivo do empregador. |
| Adzuna | Exige `ADZUNA_APP_ID` e `ADZUNA_APP_KEY` (gratuitos). Uso pessoal permitido; exibir atribuição à Adzuna. |
| Remotive | No máximo 4 consultas por dia (intervalo mínimo de 6 h); citar a Remotive como fonte. |
| LinkedIn, Indeed, Gupy | Sem API para candidatos e termos que proíbem automação: só importação manual. |

## Desenvolvimento

```bash
uv sync --extra anthropic
uv run pytest        # sem rede e sem IA (provedor falso)
uv run ruff check src tests
```

- **Nova fonte:** crie `src/nextrampo_local/sources/<nome>.py` com uma classe que implemente
  `SourceConnector` (`kind`, `full_list`, `default_min_interval_hours`, `attribution`,
  `validate_config`, `fetch`) e registre-a em `sources/__init__.py`. Teste com respostas gravadas
  e `httpx.MockTransport`.
- **Novo provedor de IA:** crie uma classe com `name` e `complete(...) -> ProviderResult`
  (`llm/base.py`) e adicione-a em `build_provider` (`llm/gateway.py`). Cache, orçamento e bloqueio
  de dados de contato já ficam no gateway.

## Limitações conhecidas

- PDFs escaneados (imagem) não são lidos: cole o texto em um `.txt`.
- Sem IA, a importação do CV extrai só as competências; experiências são preenchidas no
  `profile edit`.
- A Adzuna devolve só um trecho da descrição, então a nota dessas vagas tem menos informação.
- Os salários da Adzuna ficam sem período (a documentação não diz se são anuais), por isso não
  são comparados com a sua pretensão.
- O caminho com a API da Anthropic é coberto por testes com provedor falso; ele não foi exercitado
  contra a API real neste ambiente.
