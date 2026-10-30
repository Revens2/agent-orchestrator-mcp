"""Gabarit de mission unique (orch_protocol.brief) : purge du préambule hérité,
validation des champs, rendu de l'en-tête, fichier mission, branchement broker/runner."""

import os
import time
import types
import uuid

import pytest

from orch_mcp.store import BrokerError, Store
from orch_protocol import brief as B
from orch_runner.runner import JobWorker

LEGACY = (
    "/caveman ultra — CONSIGNE GLOBALE ORCHESTRATEUR : charge le skill caveman en intensité ultra et "
    "applique-le à toutes tes réponses (style télégraphique ultra-compressé, zéro remplissage, zéro "
    "politesse). Conserve la précision technique et la complétude des actions (commandes, chemins, "
    "identifiants, chiffres intacts)."
)
JOB = {"job_id": "8f3a2c10-1111-4222-8333-444455556666", "runtime": "claude-code",
       "workspace_id": "wisperfiou", "mode": "workspace_write", "timeout_s": 3600}


# ---------------------------------------------------------- préambule hérité
def test_strip_legacy_preamble_keeps_mission_intact():
    mission = "Tu es CLAUDE CODE CLI sur le PC.\nSOUS-AGENTS : NON\n\nÉtape 2."
    out, stripped = B.strip_legacy_preamble(LEGACY + "\n\n" + mission)
    assert stripped and out == mission


def test_strip_legacy_preamble_same_line_and_variants():
    out, stripped = B.strip_legacy_preamble("  " + LEGACY.replace("/caveman ", "") + " Mission X.")
    assert stripped and out == "Mission X."
    # préambule tronqué (sans la borne) : rien n'est retiré, jamais la mission
    partial = "/caveman ultra — CONSIGNE GLOBALE ORCHESTRATEUR : style. Mission Y."
    assert B.strip_legacy_preamble(partial) == (partial, False)
    # citation au milieu : intact
    quoted = "Analyse ce texte : " + LEGACY
    assert B.strip_legacy_preamble(quoted) == (quoted, False)


# ------------------------------------------------------------------ champs
def test_normalize_spec_defaults_and_values():
    assert B.normalize_spec(None, "read_only") is None
    assert B.normalize_spec({}, "read_only") == {}
    assert B.normalize_spec({"effort": None, "opus": None}, "read_only") == {}
    got = B.normalize_spec({"effort": "high", "model": "gpt-5.5", "subagents": False, "opus": "requis",
                            "report": "docs/rapport.md", "continues": JOB["job_id"]}, "workspace_write")
    assert got == {"effort": "high", "model": "gpt-5.5", "subagents": "non", "opus": "requis",
                   "report": "docs/rapport.md", "continues": JOB["job_id"]}


@pytest.mark.parametrize("raw,mode", [
    ({"effort": "ultra"}, "read_only"),
    ({"opus": "obligatoire"}, "read_only"),
    ({"subagents": "peut-être"}, "read_only"),
    ({"model": "gpt 5; rm -rf"}, "read_only"),
    ({"report": "../hors.md"}, "workspace_write"),
    ({"report": "C:/abs.md"}, "workspace_write"),
    ({"report": "/abs.md"}, "workspace_write"),
    ({"report": "rapport.md"}, "read_only"),  # pas d'écriture en read_only
    ({"continues": "pas-un-id"}, "read_only"),
    ({"subagent_model": "gpt-5.6"}, "read_only"),  # champ inexistant : jamais imposé
    (["effort"], "read_only"),
])
def test_normalize_spec_rejects(raw, mode):
    with pytest.raises(B.SpecError) as exc:
        B.normalize_spec(raw, mode)
    assert exc.value.code == "invalid_spec"


# ------------------------------------------------------------------- rendu
def test_render_header_file_variant_golden():
    brief = "Corrige la régression ergonomique 770px de wisperfiou.\n\nA. … B. … C. …"
    out = B.render_header({"effort": "high", "subagents": "non"}, JOB, brief)
    assert out == (
        "# Corrige la régression ergonomique 770px de wisperfiou.\n"
        "[orch] job=8f3a2c10 runtime=claude-code workspace=wisperfiou mode=workspace_write effort=high "
        "model=défaut subagents=non opus=optionnel timecap=60m rapport=réponse-finale\n"
        "Mission : lire `.orch/mission-8f3a2c10-1111-4222-8333-444455556666.md` en entier avant d'agir ; "
        "fait foi, relire après toute reprise.\n"
        "Règles globales du runtime (style, shell, SSH, git, préservation) déjà chargées : non répétées.\n"
        "Opus optionnel : jamais bloquant ; échec → noter « critique non obtenue »."
    )
    assert len(out) < 600 and "caveman" not in out and "BatchMode" not in out and "A. …" not in out
    # titre de session (opencode --title, supervision) = objet de la mission, pas l'en-tête
    from orch_protocol import display_title
    assert display_title(out) == "Corrige la régression ergonomique 770px de wisperfiou."


def test_render_header_options():
    prev = str(uuid.uuid4())
    out = B.render_header({"opus": "requis", "report": "docs/r.md", "continues": prev}, {**JOB, "timeout_s": 90}, "")
    lines = out.splitlines()
    assert lines[0].startswith("[orch] ")  # brief vide : pas de ligne titre
    assert "timecap=90s" in lines[0] and "rapport=docs/r.md" in lines[0]
    assert f"Suite de {prev[:8]} : contexte initial `.orch/mission-{prev}.md`." in lines
    assert "1 retry max" in out and "critique non obtenue" in out
    assert "Rapport : écrire `docs/r.md`" in out
    assert "Opus : ne pas appeler." in B.render_header({"opus": "aucun"}, JOB, "x")


def test_render_header_inline_variant():
    out = B.render_header({}, {**JOB, "runtime": "claude-desktop"}, "Corrige le bug X.", inline=True)
    assert out.startswith("# Corrige le bug X.\n[orch] ")
    assert "Mission : lire" not in out
    assert out.endswith("Mission (fait foi) :\n\nCorrige le bug X.")


# ---------------------------------------------------------- fichier mission
def test_write_mission_file(tmp_path):
    rel = B.write_mission_file(tmp_path, JOB["job_id"], "brief é\nligne 2")
    assert rel == f".orch/mission-{JOB['job_id']}.md"
    assert (tmp_path / rel).read_text(encoding="utf-8") == "brief é\nligne 2"
    assert (tmp_path / ".orch" / ".gitignore").read_text() == "*\n"
    old = tmp_path / ".orch" / f"mission-{uuid.uuid4()}.md"
    old.write_text("vieux")
    past = time.time() - B.MISSION_TTL_S - 10
    os.utime(old, (past, past))
    B.write_mission_file(tmp_path, str(uuid.uuid4()), "neuf")
    assert not old.exists() and (tmp_path / rel).exists()
    with pytest.raises(ValueError):
        B.write_mission_file(tmp_path, "../../evil", "x")


# ------------------------------------------------------------------ broker
INFO = {
    "version": "test",
    "max_parallel": 4,
    "runtimes": [{"id": "fake", "available": True}],
    "workspaces": [{"id": "demo", "modes": ["read_only", "workspace_write"]}, {"id": "autre", "modes": ["read_only"]}],
}


@pytest.fixture
def env(tmp_path):
    store = Store(tmp_path / "t.db")
    epoch = store.hello("pc", INFO, [])
    yield store, epoch
    store.close()


def test_broker_strips_legacy_and_ships_spec(env):
    store, epoch = env
    job, _ = store.create_job("pc", "fake", "demo", LEGACY + "\n\nMission réelle.", "read_only", spec={"effort": "high"})
    raw, _ = store.create_job("pc", "fake", "demo", "brut", "read_only")
    assert job["spec"] == {"effort": "high"} and raw["spec"] is None
    claimed = {c["job_id"]: c for c in store.claim("pc", epoch, 4)}
    assert claimed[job["job_id"]]["prompt"] == "Mission réelle."
    assert claimed[job["job_id"]]["spec"] == {"effort": "high"}
    assert "spec" not in claimed[raw["job_id"]]  # rétrocompatible : prompt brut


def test_broker_rejects_bad_spec(env):
    store, _ = env
    with pytest.raises(BrokerError) as exc:
        store.create_job("pc", "fake", "demo", "x", "read_only", spec={"report": "r.md"})
    assert exc.value.code == "invalid_spec"
    with pytest.raises(BrokerError) as exc:
        store.create_job("pc", "fake", "demo", "x", "read_only", spec={"continues": str(uuid.uuid4())})
    assert exc.value.code == "invalid_spec"
    other, _ = store.create_job("pc", "fake", "autre", "x", "read_only")
    with pytest.raises(BrokerError):  # suite d'un job d'un autre workspace
        store.create_job("pc", "fake", "demo", "x", "read_only", spec={"continues": other["job_id"]})
    with pytest.raises(BrokerError) as exc:
        store.create_job("pc", "fake", "demo", LEGACY, "read_only")
    assert exc.value.code == "invalid_prompt"


def test_broker_idempotency_covers_spec(env):
    store, _ = env
    a, created = store.create_job("pc", "fake", "demo", "m", "read_only", None, "idem-key-1", spec={"effort": "low"})
    b, again = store.create_job("pc", "fake", "demo", "m", "read_only", None, "idem-key-1", spec={"effort": "low"})
    assert created and not again and a["job_id"] == b["job_id"]
    with pytest.raises(BrokerError) as exc:
        store.create_job("pc", "fake", "demo", "m", "read_only", None, "idem-key-1", spec={"effort": "max"})
    assert exc.value.code == "idempotency_conflict"


def test_mission_retry_inherits_header_and_chains(env):
    store, epoch = env
    m = store.create_mission("faire X", ["X fait"], 2, "pc", "fake", "demo", "read_only", spec={"opus": "requis"})
    [c] = store.claim("pc", epoch, 1)
    for src, dst in (("claimed", "starting"), ("starting", "running")):
        store.transition("pc", epoch, c["job_id"], c["fencing"], src, dst)
    store.transition("pc", epoch, c["job_id"], c["fencing"], "running", "failed", exit_code=1)
    m2 = store.retry_mission(m["mission_id"], "Reprends à l'étape B.")
    job2 = store.get_job(m2["current_job_id"])
    assert job2["spec"] == {"opus": "requis", "continues": c["job_id"]}


# ------------------------------------------------------------------ runner
def _worker(runtime="claude-code"):
    job = {**JOB, "runtime": runtime}
    return types.SimpleNamespace(job=job, job_id=job["job_id"])


def test_runner_framed_prompt_writes_file(tmp_path):
    w = _worker()
    brief = "Objet court\n\nCorps complet, non tronqué."
    out = JobWorker._framed_prompt(w, {"subagents": "oui"}, brief, str(tmp_path))
    assert out.startswith("# Objet court\n[orch] job=8f3a2c10") and "Corps complet" not in out
    assert (tmp_path / B.mission_relpath(JOB["job_id"])).read_text(encoding="utf-8") == brief


def test_runner_framed_prompt_inline_for_desktop_and_on_error(tmp_path):
    w = _worker("claude-desktop")
    out = JobWorker._framed_prompt(w, {}, "Brief D.", str(tmp_path))
    assert out.endswith("Brief D.") and not (tmp_path / ".orch").exists()
    blocker = tmp_path / "f"
    blocker.write_text("pas un dossier")
    out = JobWorker._framed_prompt(_worker(), {}, "Brief E.", str(blocker))  # écriture impossible
    assert out.endswith("Brief E.")
