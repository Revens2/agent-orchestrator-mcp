"""Gabarit de mission unique : en-tête structuré court + brief sur disque.

Remplace le préambule collé par l'orchestrateur devant chaque mission
(« /caveman ultra — CONSIGNE GLOBALE ORCHESTRATEUR … » + routage, sous-agents,
Opus, SSH, préservation, format de rapport). Le style, les règles shell/SSH/git
et la préservation vivent dans les instructions globales de chaque runtime
(CLAUDE.md / AGENTS.md) : l'en-tête ne les répète pas.

- broker : `normalize_spec` valide les champs, `strip_legacy_preamble` retire
  l'ancien préambule constant ;
- runner : `write_mission_file` pose le brief dans `<workspace>/.orch/` (ignoré
  par git), `render_header` produit le prompt réellement transmis à l'agent.
Pur (stdlib), partagé broker/runner.
"""

from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Any

EFFORTS = ("low", "medium", "high", "xhigh", "max")
SUBAGENTS = ("oui", "non", "auto")
OPUS = ("aucun", "optionnel", "requis")
SPEC_FIELDS = ("effort", "model", "subagents", "opus", "report", "continues")

MISSION_DIR = ".orch"
MISSION_TTL_S = 14 * 86_400
# Runtimes sans accès fichier (Claude Desktop via UIA) : brief inline.
INLINE_RUNTIMES = frozenset({"claude-desktop"})

_MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/\-]{0,63}$")
_REPORT_RE = re.compile(r"^[A-Za-z0-9_\-][A-Za-z0-9._\-/]{0,119}$")
_JOB_ID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")

# Préambule historique : phrase constante en tête (53/53 occurrences 2026-10-19..29).
# Ne retire QUE cette phrase (bornée par « chiffres intacts). ») : jamais la mission.
_LEGACY_RE = re.compile(
    r"\A\s*(?:/caveman\s+)?ultra\s*[—–-]\s*CONSIGNE\s+GLOBALE\s+ORCHESTRATEUR\s*:[^\n]*?chiffres\s+intacts\)\.[ \t]*",
    re.IGNORECASE,
)


class SpecError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def strip_legacy_preamble(prompt: str) -> tuple[str, bool]:
    """Retire le paragraphe « /caveman ultra — CONSIGNE GLOBALE ORCHESTRATEUR … »
    s'il ouvre le prompt. Le corps de mission n'est jamais touché."""
    m = _LEGACY_RE.match(prompt)
    if not m:
        return prompt, False
    return prompt[m.end():].lstrip(" \t\r\n"), True


def normalize_spec(raw: dict[str, Any] | None, mode: str) -> dict[str, Any] | None:
    """Valide les champs d'en-tête. None = pas de gabarit (prompt transmis tel quel) ;
    {} = gabarit avec valeurs par défaut. Champ à None = absent."""
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise SpecError("invalid_spec", "en-tête : objet attendu")
    raw = {k: v for k, v in raw.items() if v is not None}
    unknown = set(raw) - set(SPEC_FIELDS)
    if unknown:
        raise SpecError("invalid_spec", f"champs inconnus : {', '.join(sorted(unknown))} ; autorisés : {', '.join(SPEC_FIELDS)}")
    spec: dict[str, Any] = {}
    effort = raw.get("effort")
    if effort is not None:
        if effort not in EFFORTS:
            raise SpecError("invalid_spec", f"effort ∈ {', '.join(EFFORTS)}")
        spec["effort"] = effort
    model = raw.get("model")
    if model is not None:
        if not isinstance(model, str) or not _MODEL_RE.match(model):
            raise SpecError("invalid_spec", "model : identifiant court [A-Za-z0-9._:/-]")
        spec["model"] = model
    sub = raw.get("subagents")
    if isinstance(sub, bool):
        sub = "oui" if sub else "non"
    if sub is not None:
        if sub not in SUBAGENTS:
            raise SpecError("invalid_spec", f"subagents ∈ {', '.join(SUBAGENTS)}")
        spec["subagents"] = sub
    opus = raw.get("opus")
    if opus is not None:
        if opus not in OPUS:
            raise SpecError("invalid_spec", f"opus ∈ {', '.join(OPUS)}")
        spec["opus"] = opus
    report = raw.get("report")
    if report is not None:
        if (not isinstance(report, str) or not _REPORT_RE.match(report) or ".." in report.split("/")
                or "//" in report):
            raise SpecError("invalid_spec", "report : chemin relatif au workspace, sans '..'")
        if mode != "workspace_write":
            raise SpecError("invalid_spec", "report fichier exige mode=workspace_write (sinon réponse finale)")
        spec["report"] = report
    cont = raw.get("continues")
    if cont is not None:
        if not isinstance(cont, str) or not _JOB_ID_RE.match(cont):
            raise SpecError("invalid_spec", "continues : job_id d'une tentative précédente")
        spec["continues"] = cont
    return spec


def mission_relpath(job_id: str) -> str:
    return f"{MISSION_DIR}/mission-{job_id}.md"


def _timecap(timeout_s: int) -> str:
    return f"{timeout_s // 60}m" if timeout_s % 60 == 0 else f"{timeout_s}s"


_OPUS_LINE = {
    "aucun": "Opus : ne pas appeler.",
    "optionnel": "Opus optionnel : jamais bloquant ; échec → noter « critique non obtenue ».",
    "requis": "Opus requis : 1 retry max sur 502/504/timeout, puis noter « critique non obtenue » et continuer.",
}


def render_header(spec: dict[str, Any], job: dict[str, Any], brief: str, *, inline: bool = False) -> str:
    """Prompt transmis à l'agent. Par défaut le brief est dans le fichier mission ;
    `inline=True` le recopie (runtime sans accès fichier). 1re ligne `# <titre>` :
    les titres de session (display_title, --title opencode) restent parlants."""
    from orch_protocol import display_title  # import local : évite un cycle

    opus = spec.get("opus", "optionnel")
    fields = [
        f"job={job['job_id'][:8]}",
        f"runtime={job['runtime']}",
        f"workspace={job['workspace_id']}",
        f"mode={job['mode']}",
        f"effort={spec.get('effort', 'défaut')}",
        f"model={spec.get('model', 'défaut')}",
        f"subagents={spec.get('subagents', 'auto')}",
        f"opus={opus}",
        f"timecap={_timecap(int(job['timeout_s']))}",
        f"rapport={spec.get('report', 'réponse-finale')}",
    ]
    title = display_title(brief, fallback="")
    lines = ([f"# {title}"] if title else []) + ["[orch] " + " ".join(fields)]
    if not inline:
        lines.append(f"Mission : lire `{mission_relpath(job['job_id'])}` en entier avant d'agir ; fait foi, relire après toute reprise.")
    if spec.get("continues"):
        lines.append(f"Suite de {spec['continues'][:8]} : contexte initial `{mission_relpath(spec['continues'])}`.")
    lines.append("Règles globales du runtime (style, shell, SSH, git, préservation) déjà chargées : non répétées.")
    lines.append(_OPUS_LINE[opus])
    if spec.get("report"):
        lines.append(f"Rapport : écrire `{spec['report']}` + résumé court en réponse finale.")
    if inline:
        lines += ["", "Mission (fait foi) :", "", brief]
    return "\n".join(lines)


def write_mission_file(cwd: str | Path, job_id: str, brief: str, now: float | None = None) -> str:
    """Écrit le brief dans `<cwd>/.orch/mission-<job_id>.md` (atomique) ; le
    dossier s'auto-ignore pour git. Purge les briefs > MISSION_TTL_S. Retourne
    le chemin relatif. OSError remonte : l'appelant repasse en inline."""
    if not _JOB_ID_RE.match(job_id):
        raise ValueError("job_id invalide")
    d = Path(cwd) / MISSION_DIR
    d.mkdir(exist_ok=True)
    ignore = d / ".gitignore"
    if not ignore.exists():
        ignore.write_text("*\n", encoding="utf-8")
    now = time.time() if now is None else now
    for old in d.glob("mission-*.md"):
        try:
            if now - old.stat().st_mtime > MISSION_TTL_S:
                old.unlink()
        except OSError:
            pass
    rel = mission_relpath(job_id)
    target = Path(cwd) / rel
    tmp = target.with_suffix(".tmp")
    tmp.write_text(brief, encoding="utf-8", newline="\n")
    tmp.replace(target)
    return rel
