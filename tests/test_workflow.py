"""Tests de validación de workflow GitHub Actions y README (T7)."""

from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).parent.parent
WORKFLOW_FILE = REPO_ROOT / ".github" / "workflows" / "run.yml"
CI_FILE = REPO_ROOT / ".github" / "workflows" / "ci.yml"
README_FILE = REPO_ROOT / "README.md"


def _pasos(path: Path, job: str) -> list[dict]:
    """Pasos de un job del workflow."""
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    return data["jobs"][job]["steps"]


def test_workflow_yaml_valido_y_completo():
    """El workflow run.yml existe, es YAML válido y contiene la estructura T7."""
    assert WORKFLOW_FILE.is_file(), f"No existe el archivo {WORKFLOW_FILE}"

    with WORKFLOW_FILE.open(encoding="utf-8") as fh:
        data = yaml.safe_load(fh)

    assert isinstance(data, dict)

    # Triggers (PyYAML puede interpretar 'on' como True)
    assert "on" in data or True in data
    triggers = data.get("on") if "on" in data else data.get(True)
    assert triggers is not None

    # Sin schedule propio: el horario lo pone pg_cron de Supabase (F4c), que
    # dispara workflow_dispatch a las 11:17 y 23:17 UTC.
    assert "schedule" not in triggers
    migracion = REPO_ROOT / "supabase" / "migrations"
    cron_sql = (migracion / "20261215194254_f4c_cron_dispara_workflow.sql").read_text(
        encoding="utf-8"
    )
    assert "'17 11,23 * * *'" in cron_sql
    assert "workflows/run.yml/dispatches" in cron_sql

    # workflow_dispatch con seed booleano default false
    dispatch = triggers.get("workflow_dispatch")
    assert isinstance(dispatch, dict)
    seed_input = dispatch.get("inputs", {}).get("seed", {})
    assert seed_input.get("type") == "boolean"
    assert seed_input.get("default") is False

    # Concurrency
    concurrency = data.get("concurrency")
    assert isinstance(concurrency, dict)
    assert concurrency.get("cancel-in-progress") is False

    # Job
    jobs = data.get("jobs", {})
    assert "run" in jobs
    job = jobs["run"]
    assert job.get("runs-on") == "ubuntu-latest"

    steps = job.get("steps", [])
    step_uses = [s.get("uses", "") for s in steps]
    step_runs = [s.get("run", "") for s in steps]

    # Checkout y setup-python
    assert any("actions/checkout" in u for u in step_uses)
    setup_step = next(s for s in steps if "actions/setup-python" in s.get("uses", ""))
    assert str(setup_step.get("with", {}).get("python-version")) == "3.12"

    # Estado en Supabase: sin actions/cache y falla si falta DATABASE_URL
    assert not any("actions/cache" in u for u in step_uses)
    guard = next(s for s in steps if "DATABASE_URL" in s.get("run", ""))
    assert "${{ secrets.DATABASE_URL }}" in guard.get("env", {}).get("DATABASE_URL")
    assert "exit 1" in guard.get("run")

    # Instalación con pip install -e .
    assert any("pip install -e ." in r for r in step_runs)

    # Ejecución con secretos y ramificación seed mediante booleanos directos
    seed_step = next(s for s in steps if s.get("run") == "python -m mapache --seed")
    assert seed_step.get("if") == "${{ inputs.seed }}"
    seed_env = seed_step.get("env", {})
    assert "${{ secrets.MP_TICKET }}" in seed_env.get("MP_TICKET", "")
    assert "${{ secrets.TELEGRAM_TOKEN }}" in seed_env.get("TELEGRAM_TOKEN", "")
    assert "${{ secrets.TELEGRAM_CHAT_ID }}" in seed_env.get("TELEGRAM_CHAT_ID", "")
    assert "${{ secrets.DATABASE_URL }}" in seed_env.get("DATABASE_URL", "")

    normal_step = next(s for s in steps if s.get("run") == "python -m mapache")
    assert normal_step.get("if") == "${{ !inputs.seed }}"
    normal_env = normal_step.get("env", {})
    assert "${{ secrets.MP_TICKET }}" in normal_env.get("MP_TICKET", "")
    assert "${{ secrets.TELEGRAM_TOKEN }}" in normal_env.get("TELEGRAM_TOKEN", "")
    assert "${{ secrets.TELEGRAM_CHAT_ID }}" in normal_env.get("TELEGRAM_CHAT_ID", "")
    assert "${{ secrets.DATABASE_URL }}" in normal_env.get("DATABASE_URL", "")


@pytest.mark.parametrize(("path", "job"), [(WORKFLOW_FILE, "run"), (CI_FILE, "verify")])
def test_actions_usan_node_24(path: Path, job: str) -> None:
    """checkout v7 y setup-python v7 corren sobre Node 24."""
    usos = [p["uses"] for p in _pasos(path, job) if "uses" in p]
    assert usos == ["actions/checkout@v7", "actions/setup-python@v7"]


def test_fallo_avisa_por_telegram_con_enlace() -> None:
    """El último paso avisa el fallo de cualquier paso previo, sin usar Python."""
    paso = _pasos(WORKFLOW_FILE, "run")[-1]
    assert paso.get("if") == "${{ failure() }}"

    env = paso["env"]
    assert env["TELEGRAM_TOKEN"] == "${{ secrets.TELEGRAM_TOKEN }}"
    assert env["TELEGRAM_CHAT_ID"] == "${{ secrets.TELEGRAM_CHAT_ID }}"
    assert env["RUN_URL"] == (
        "${{ github.server_url }}/${{ github.repository }}"
        "/actions/runs/${{ github.run_id }}"
    )

    script = paso["run"]
    assert "api.telegram.org" in script
    assert "$RUN_URL" in script
    # Python puede ser justamente lo que falló (instalación).
    assert "python" not in script
    # Los secretos solo entran por env, nunca interpolados en el script.
    assert "${{" not in script


def test_evaluacion_condicion_cron_y_dispatch():
    """Valida la lógica de evaluación de inputs.seed para cron y dispatch.

    En cron, inputs no existe (falsy), por lo que !inputs.seed es True
    y ejecuta el paso normal sin flags adicionales.
    """

    def eval_steps(inputs: dict[str, bool] | None) -> tuple[bool, bool]:
        val = bool(inputs.get("seed")) if inputs else False
        return val, not val

    # Caso 1: Cron schedule (inputs no existe)
    seed_cron, normal_cron = eval_steps(None)
    assert not seed_cron
    assert normal_cron

    # Caso 2: dispatch manual con seed=false
    seed_disp_f, normal_disp_f = eval_steps({"seed": False})
    assert not seed_disp_f
    assert normal_disp_f

    # Caso 3: dispatch manual con seed=true
    seed_disp_t, normal_disp_t = eval_steps({"seed": True})
    assert seed_disp_t
    assert not normal_disp_t


def test_readme_documenta_secretos_seed_y_logs():
    """README documenta cómo configurar secretos, ejecutar seed inicial y ver logs."""
    assert README_FILE.is_file(), f"No existe {README_FILE}"
    content = README_FILE.read_text(encoding="utf-8")

    assert "MP_TICKET" in content
    assert "TELEGRAM_TOKEN" in content
    assert "TELEGRAM_CHAT_ID" in content
    assert "seed" in content.lower()
    assert "log" in content.lower() or "actions" in content.lower()


def test_readme_documenta_uso_local_y_fallos() -> None:
    """README cubre instalación, web local, verificación y aviso de fallos."""
    content = README_FILE.read_text(encoding="utf-8")
    assert 'pip install -e ".[dev]"' in content
    assert "python -m mapache --dry-run" in content
    assert "python -m mapache.web" in content
    assert "verify.sh" in content
    assert "## Si una ejecución falla" in content


def test_avisos_a_usuarios_van_despues_del_bot() -> None:
    """F5: paso propio, sin seed, y sin el chat ni el ticket del dueño."""
    pasos = _pasos(WORKFLOW_FILE, "run")
    comandos = [p.get("run", "") for p in pasos]
    i = comandos.index("python -m mapache.avisos")
    assert i == comandos.index("python -m mapache") + 1
    assert pasos[i]["if"] == "${{ !inputs.seed }}"
    assert set(pasos[i]["env"]) == {"TELEGRAM_TOKEN", "DATABASE_URL", "MAPACHE_URL"}
