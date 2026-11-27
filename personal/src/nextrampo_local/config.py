"""Local settings: data directory and `config.toml`.

Secrets never live in the config file: API keys come from environment variables
(ANTHROPIC_API_KEY, ADZUNA_APP_ID, ADZUNA_APP_KEY).
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_CONFIG = """\
# NexTrampo Local — configuração.
# Chaves de API NÃO ficam aqui: use variáveis de ambiente
# (ANTHROPIC_API_KEY, ADZUNA_APP_ID, ADZUNA_APP_KEY).

[llm]
# none = só regras determinísticas (sem custo); anthropic = API da Anthropic; ollama = modelo local
provider = "none"
model = "claude-opus-5-5"
ollama_url = "http://localhost:11434"
monthly_budget_usd = 10.0

# Modelo e esforço por tarefa (opcional). Ex.: extract_requirements = "claude-haiku-5-5"
[llm.task_models]

[llm.effort]
structure_profile = "medium"
extract_requirements = "low"
transferable_skills = "medium"
tailor_resume = "medium"
cover_letter = "medium"

# Preço em US$ por milhão de tokens (entrada, saída), usado só para estimar custo.
[llm.prices]
"claude-opus-5-5" = [4.0, 20.0]
"claude-sonnet-5-5" = [2.0, 10.0]
"claude-haiku-5-5" = [0.10, 0.50]

[matching]
# Pesos da nota (somam 100).
must_have = 35
experience = 20
nice_to_have = 10
title = 10
languages = 10
location = 10
salary = 5
# Vagas analisadas pela IA por dia (as de maior pré-nota primeiro).
llm_daily_limit = 20
# Pré-nota mínima para a vaga ser analisada pela IA.
llm_min_prescore = 40

[applications]
# Limite diário de candidaturas marcadas como enviadas (qualidade acima de volume).
daily_limit = 5
"""


@dataclass
class Settings:
    home: Path
    provider: str = "none"
    model: str = "claude-opus-5-5"
    ollama_url: str = "http://localhost:11434"
    monthly_budget_usd: float = 10.0
    task_models: dict[str, str] = field(default_factory=dict)
    effort: dict[str, str] = field(default_factory=dict)
    prices: dict[str, tuple[float, float]] = field(default_factory=dict)
    weights: dict[str, float] = field(default_factory=dict)
    llm_daily_limit: int = 20
    llm_min_prescore: int = 40
    applications_daily_limit: int = 5

    @property
    def db_path(self) -> Path:
        return self.home / "nextrampo.db"

    @property
    def out_dir(self) -> Path:
        return self.home / "out"

    @property
    def config_path(self) -> Path:
        return self.home / "config.toml"

    def model_for(self, task: str) -> str:
        return self.task_models.get(task, self.model)

    def effort_for(self, task: str) -> str:
        return self.effort.get(task, "medium")


DEFAULT_WEIGHTS = {
    "must_have": 35.0,
    "experience": 20.0,
    "nice_to_have": 10.0,
    "title": 10.0,
    "languages": 10.0,
    "location": 10.0,
    "salary": 5.0,
}


def home_dir() -> Path:
    return Path(os.environ.get("NEXTRAMPO_HOME", Path.home() / ".nextrampo")).expanduser()


def ensure_home(home: Path | None = None) -> Path:
    """Create the private data directory (0700) and a default config if missing."""
    home = home or home_dir()
    home.mkdir(parents=True, exist_ok=True)
    os.chmod(home, 0o700)
    (home / "out").mkdir(exist_ok=True)
    cfg = home / "config.toml"
    if not cfg.exists():
        cfg.write_text(DEFAULT_CONFIG, encoding="utf-8")
        os.chmod(cfg, 0o600)
    return home


def load_settings(home: Path | None = None) -> Settings:
    home = home or home_dir()
    data: dict = {}
    cfg = home / "config.toml"
    if cfg.exists():
        with cfg.open("rb") as fh:
            data = tomllib.load(fh)
    llm = data.get("llm", {})
    matching = data.get("matching", {})
    weights = {k: float(matching.get(k, v)) for k, v in DEFAULT_WEIGHTS.items()}
    prices = {k: (float(v[0]), float(v[1])) for k, v in llm.get("prices", {}).items()}
    return Settings(
        home=home,
        provider=str(llm.get("provider", "none")),
        model=str(llm.get("model", "claude-opus-5-5")),
        ollama_url=str(llm.get("ollama_url", "http://localhost:11434")),
        monthly_budget_usd=float(llm.get("monthly_budget_usd", 10.0)),
        task_models=dict(llm.get("task_models", {})),
        effort=dict(llm.get("effort", {})),
        prices=prices,
        weights=weights,
        llm_daily_limit=int(matching.get("llm_daily_limit", 20)),
        llm_min_prescore=int(matching.get("llm_min_prescore", 40)),
        applications_daily_limit=int(data.get("applications", {}).get("daily_limit", 5)),
    )
