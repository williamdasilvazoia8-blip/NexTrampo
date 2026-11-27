"""Deterministic text helpers: normalization, hashing, skill aliases, simple detectors."""

from __future__ import annotations

import hashlib
import html
import re
import unicodedata
from html.parser import HTMLParser
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

# --------------------------------------------------------------------------- basics


def strip_accents(value: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", value) if not unicodedata.combining(c))


def norm(value: str | None) -> str:
    """Lowercase, accent-free, single-spaced, punctuation reduced to spaces."""
    if not value:
        return ""
    value = strip_accents(value).lower()
    value = re.sub(r"[^a-z0-9+#.]+", " ", value)
    return re.sub(r"\s+", " ", value).strip()


def squash(value: str) -> str:
    """Collapse whitespace, keep case and accents (used for evidence checks)."""
    return re.sub(r"\s+", " ", value).strip()


def contains_quote(haystack: str, quote: str) -> bool:
    """True when `quote` appears literally in `haystack`, ignoring whitespace and case."""
    q = squash(quote).lower()
    return bool(q) and q in squash(haystack).lower()


def sha256(*parts: str) -> str:
    h = hashlib.sha256()
    for part in parts:
        h.update(part.encode("utf-8"))
        h.update(b"\x1f")
    return h.hexdigest()


# --------------------------------------------------------------------------- html


class _TextExtractor(HTMLParser):
    BLOCK = {"p", "div", "br", "li", "ul", "ol", "h1", "h2", "h3", "h4", "h5", "h6", "tr"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):  # noqa: ANN001
        if tag in {"script", "style"}:
            self._skip += 1
        elif tag in self.BLOCK:
            self.parts.append("\n")
            if tag == "li":
                self.parts.append("- ")

    def handle_endtag(self, tag):  # noqa: ANN001
        if tag in {"script", "style"} and self._skip:
            self._skip -= 1
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_data(self, data):  # noqa: ANN001
        if not self._skip:
            self.parts.append(data)


def html_to_text(value: str | None) -> str:
    """Convert (possibly entity-escaped) HTML into readable plain text."""
    if not value:
        return ""
    if "&lt;" in value and "<" not in value:
        value = html.unescape(value)
    parser = _TextExtractor()
    parser.feed(value)
    text = "".join(parser.parts)
    lines = [re.sub(r"[ \t\xa0]+", " ", line).strip() for line in text.splitlines()]
    out: list[str] = []
    for line in lines:
        if line or (out and out[-1]):
            out.append(line)
    return "\n".join(out).strip()


# --------------------------------------------------------------------------- urls

_TRACKING = re.compile(r"^(utm_|gh_src|gh_jid|lever-|source|ref|src|trk|fbclid|gclid)", re.I)


def canonical_url(url: str | None) -> str:
    if not url:
        return ""
    parts = urlsplit(url.strip())
    query = [(k, v) for k, v in parse_qsl(parts.query) if not _TRACKING.match(k)]
    path = parts.path.rstrip("/") or "/"
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), path, urlencode(query), ""))


# --------------------------------------------------------------------------- detectors

_WORK_MODES = [
    ("hybrid", r"\bh[ií]brid[oa]\b|\bhybrid\b"),
    ("remote", r"\bremot[oa]\b|\bremote\b|home[ -]?office|anywhere|teletrabalho|telecommute"),
    ("onsite", r"\bpresencial\b|on[- ]?site|in[- ]office|in office"),
]


def detect_work_mode(*texts: str | None) -> str | None:
    blob = " ".join(t for t in texts if t).lower()
    for mode, pattern in _WORK_MODES:
        if re.search(pattern, blob):
            return mode
    return None


_SENIORITY = [
    ("intern", r"\bestagi[aá]ri[oa]\b|\bestagio\b|\best[aá]gio\b|\bintern(ship)?\b|\btrainee\b"),
    ("lead", r"\blead\b|\bl[ií]der\b|\bstaff\b|\bprincipal\b|\bhead\b|\bmanager\b|\bgerente\b"),
    ("senior", r"\bs[eê]nior\b|\bsr\.?\b|\bespecialista\b"),
    ("mid", r"\bpleno\b|\bpl\b|\bmid(-level)?\b|\bmiddle\b|\bintermediate\b"),
    ("junior", r"\bj[uú]nior\b|\bjr\.?\b|\bentry[- ]level\b|\bassociate\b"),
]
SENIORITY_ORDER = ["intern", "junior", "mid", "senior", "lead"]


def detect_seniority(title: str | None) -> str | None:
    if not title:
        return None
    low = title.lower()
    for level, pattern in _SENIORITY:
        if re.search(pattern, low):
            return level
    return None


_COUNTRY_WORDS = {
    "BR": [
        "brasil",
        "brazil",
        "sao paulo",
        "rio de janeiro",
        "belo horizonte",
        "curitiba",
        "porto alegre",
        "recife",
        "florianopolis",
        "brasilia",
        "campinas",
        "salvador",
        "fortaleza",
        "goiania",
        "manaus",
        "belem",
        "vitoria",
    ],
    "PT": ["portugal", "lisboa", "lisbon", "porto, portugal"],
    "US": [
        "united states",
        "usa",
        "u.s.",
        "new york",
        "san francisco",
        "seattle",
        "austin",
        "boston",
        "chicago",
        "los angeles",
    ],
    "GB": ["united kingdom", "london", "england", "uk"],
    "CA": ["canada", "toronto", "vancouver", "montreal"],
    "DE": ["germany", "deutschland", "berlin", "munich", "munchen"],
    "ES": ["spain", "espana", "madrid", "barcelona"],
    "MX": ["mexico", "ciudad de mexico", "cdmx", "guadalajara"],
    "AR": ["argentina", "buenos aires"],
    "NL": ["netherlands", "amsterdam"],
    "FR": ["france", "paris"],
    "IE": ["ireland", "dublin"],
    "IN": ["india", "bangalore", "bengaluru", "hyderabad", "mumbai", "pune"],
    "AU": ["australia", "sydney", "melbourne"],
    "SG": ["singapore"],
    "PL": ["poland", "warsaw", "krakow"],
    "IT": ["italy", "milan", "rome"],
    "CO": ["colombia", "bogota", "medellin"],
    "CL": ["chile", "santiago"],
    "JP": ["japan", "tokyo"],
}
# Two-letter codes trusted on their own: none of them is also a US state abbreviation
# (CA, CO, IN, DE, AR... are ambiguous: "Denver, CO" is Colorado, not Colombia).
_COUNTRY_CODES = {
    "BR",
    "PT",
    "GB",
    "ES",
    "MX",
    "NL",
    "FR",
    "IE",
    "AU",
    "SG",
    "PL",
    "IT",
    "CL",
    "JP",
    "US",
}
_US_STATES = set(
    "AL AK AZ AR CA CO CT DE FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH "
    "NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY DC".split()
)


def detect_countries(location: str | None) -> list[str]:
    if not location:
        return []
    low = " " + norm(location) + " "
    found = []
    for code, words in _COUNTRY_WORDS.items():
        if any(f" {norm(w)} " in low for w in words):
            found.append(code)
    if not found:
        for state in re.findall(r",\s*([A-Z]{2})\b", location):
            if state in _US_STATES:
                found.append("US")
                break
    for token in re.findall(r"\b[A-Z]{2}\b", location):
        if token in _COUNTRY_CODES and token not in found:
            found.append(token)
    return found


_STOP = {
    "pt": {
        "de",
        "para",
        "com",
        "uma",
        "voce",
        "você",
        "nossa",
        "sao",
        "são",
        "experiencia",
        "experiência",
        "vaga",
        "empresa",
        "conhecimento",
        "trabalhar",
        "equipe",
        "não",
    },
    "en": {
        "the",
        "and",
        "with",
        "you",
        "our",
        "experience",
        "team",
        "will",
        "work",
        "skills",
        "we",
        "your",
        "are",
        "for",
    },
    "es": {
        "con",
        "para",
        "una",
        "experiencia",
        "equipo",
        "nuestro",
        "conocimientos",
        "trabajar",
        "empresa",
        "somos",
    },
}


def detect_language(text: str | None) -> str | None:
    if not text:
        return None
    words = re.findall(r"[a-zà-ÿ]+", text.lower())
    if len(words) < 8:
        return None
    scores = {lang: sum(1 for w in words if w in stop) for lang, stop in _STOP.items()}
    best = max(scores, key=scores.get)
    return best if scores[best] >= 3 else None


# --------------------------------------------------------------------------- skills

# canonical -> aliases. Aliases starting with "=" are matched case-sensitively.
SKILL_ALIASES: dict[str, list[str]] = {
    # Ambiguous words (rest, node, spring, excel, swift, rust, R, C, Go...) are only matched
    # case-sensitively ("=Name") or inside unambiguous phrases, to avoid false positives
    # such as "the rest of the team" or "R&D".
    "Python": ["python", "python3"],
    "Java": ["java"],
    "JavaScript": ["javascript", "ecmascript", "=JS"],
    "TypeScript": ["typescript", "=TS"],
    "Go": ["golang", "=Go"],
    "Rust": ["=Rust", "rustlang"],
    "C": ["c language", "linguagem c", "ansi c"],
    "C++": ["c++", "cpp"],
    "C#": ["c#", "csharp"],
    ".NET": [".net", "dotnet", "asp.net"],
    "Kotlin": ["kotlin"],
    "Swift": ["=Swift", "swiftui"],
    "PHP": ["php"],
    "Ruby": ["ruby"],
    "Ruby on Rails": ["ruby on rails", "=Rails"],
    "Scala": ["scala"],
    "Elixir": ["=Elixir"],
    "R": ["r language", "linguagem r", "rstudio", "tidyverse"],
    "SQL": ["sql"],
    "PostgreSQL": ["postgresql", "postgres", "psql"],
    "MySQL": ["mysql"],
    "SQL Server": ["sql server", "mssql"],
    "Oracle": ["=Oracle", "oracle database", "pl/sql", "plsql"],
    "MongoDB": ["mongodb", "=Mongo"],
    "Redis": ["redis"],
    "Elasticsearch": ["elasticsearch", "elastic search", "opensearch"],
    "Kafka": ["kafka"],
    "RabbitMQ": ["rabbitmq"],
    "Spark": ["=Spark", "pyspark", "apache spark"],
    "Airflow": ["airflow"],
    "dbt": ["=dbt"],
    "Snowflake": ["=Snowflake"],
    "BigQuery": ["bigquery"],
    "Databricks": ["databricks"],
    "Pandas": ["pandas"],
    "NumPy": ["numpy"],
    "scikit-learn": ["scikit-learn", "sklearn"],
    "TensorFlow": ["tensorflow"],
    "PyTorch": ["pytorch"],
    "Machine Learning": ["machine learning", "aprendizado de maquina", "ml engineer"],
    "LLM": ["llm", "llms", "large language model", "large language models"],
    "NLP": ["nlp", "processamento de linguagem natural", "natural language processing"],
    "Django": ["django"],
    "Flask": ["=Flask"],
    "FastAPI": ["fastapi"],
    "Spring": ["spring boot", "spring framework", "=Spring Boot"],
    "Node.js": ["node.js", "nodejs", "=Node"],
    "Express": ["express.js", "expressjs"],
    "NestJS": ["nestjs", "nest.js"],
    "React": ["=React", "react.js", "reactjs"],
    "React Native": ["react native"],
    "Next.js": ["next.js", "nextjs"],
    "Vue.js": ["=Vue", "vue.js", "vuejs"],
    "Angular": ["=Angular", "angularjs"],
    "Svelte": ["svelte"],
    "HTML": ["html", "html5"],
    "CSS": ["css", "css3"],
    "Tailwind CSS": ["tailwind", "tailwindcss"],
    "GraphQL": ["graphql"],
    "REST": ["restful", "rest api", "rest apis", "apis rest", "api rest", "=REST"],
    "gRPC": ["grpc"],
    "Microservices": ["microservices", "microsservicos", "micro servicos"],
    "AWS": ["aws", "amazon web services"],
    "GCP": ["gcp", "google cloud"],
    "Azure": ["=Azure", "microsoft azure"],
    "Docker": ["docker"],
    "Kubernetes": ["kubernetes", "k8s"],
    "Terraform": ["terraform"],
    "Ansible": ["ansible"],
    "Linux": ["linux"],
    "Git": ["git"],
    "CI/CD": ["ci/cd", "ci cd", "continuous integration", "integracao continua"],
    "GitHub Actions": ["github actions"],
    "Jenkins": ["jenkins"],
    "Observability": ["observability", "observabilidade", "prometheus", "grafana", "datadog"],
    "TDD": ["tdd", "test driven development"],
    "Unit Testing": ["unit testing", "testes unitarios", "pytest", "jest", "junit"],
    "Agile": ["agile", "scrum", "kanban", "metodologias ageis"],
    "Figma": ["figma"],
    "Power BI": ["power bi", "powerbi"],
    "Tableau": ["tableau"],
    "Excel": ["=Excel", "microsoft excel"],
    "SAP": ["=SAP"],
    "Salesforce": ["salesforce"],
    "Data Engineering": ["data engineering", "engenharia de dados"],
    "Data Analysis": ["data analysis", "analise de dados"],
    "Statistics": ["statistics", "estatistica"],
    "Security": [
        "appsec",
        "application security",
        "seguranca da informacao",
        "cybersecurity",
        "information security",
    ],
    "Android": ["android"],
    "iOS": ["=iOS"],
    "Flutter": ["flutter"],
}


# Canonical names too ambiguous to match on their own ("R&D", "American Express").
_NO_CANONICAL = {"R", "C", "Express"}


def _alias_pattern(alias: str) -> re.Pattern[str]:
    if alias.startswith("="):
        token = re.escape(alias[1:])
        return re.compile(rf"(?<![A-Za-z0-9+#]){token}(?![A-Za-z0-9+#])")
    token = re.escape(norm(alias))
    return re.compile(rf"(?<![a-z0-9+#]){token}(?![a-z0-9+#])")


_COMPILED: list[tuple[str, re.Pattern[str], bool]] = [
    (canon, _alias_pattern(alias), alias.startswith("="))
    for canon, aliases in SKILL_ALIASES.items()
    for alias in [*aliases, *([] if canon in _NO_CANONICAL else ["=" + canon])]
]


def canonical_skill(name: str) -> str:
    """Map a free-form skill name onto the dictionary's canonical name when possible."""
    n = norm(name)
    for canon, aliases in SKILL_ALIASES.items():
        if n == norm(canon) or any(n == norm(a.lstrip("=")) for a in aliases):
            return canon
    return name.strip()


def find_skills(text: str, extra: list[str] | None = None) -> list[str]:
    """Canonical skills mentioned in `text`, in order of first appearance."""
    if not text:
        return []
    low = norm(text)
    hits: list[tuple[int, str]] = []
    seen: set[str] = set()
    for canon, pattern, case_sensitive in _COMPILED:
        if canon in seen:
            continue
        m = pattern.search(text if case_sensitive else low)
        if m:
            seen.add(canon)
            hits.append((m.start(), canon))
    for name in extra or []:
        canon = canonical_skill(name)
        if canon in seen or not norm(name):
            continue
        m = _alias_pattern(name).search(low)
        if m:
            seen.add(canon)
            hits.append((m.start(), canon))
    return [c for _, c in sorted(hits)]


def token_similarity(a: str, b: str) -> float:
    """Jaccard similarity of normalized word sets (0..1)."""
    sa, sb = set(norm(a).split()), set(norm(b).split())
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / len(sa | sb)
