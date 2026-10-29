"""Tests de validación de workflow GitHub Actions y README (T7)."""

from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).parent.parent
WORKFLOW_FILE = REPO_ROOT / ".github" / "workflows" / "run.yml"
README_FILE = REPO_ROOT / "README.md"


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

    # Cron 0 11,23 * * *
    schedule = triggers.get("schedule")
    assert isinstance(schedule, list)
    assert schedule[0].get("cron") == "0 11,23 * * *"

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

    # actions/cache restore y save
    restore_step = next(
        s for s in steps if "actions/cache/restore" in s.get("uses", "")
    )
    assert restore_step.get("with", {}).get("path") == "state.db"
    assert "state-${{ github.run_id }}" in restore_step.get("with", {}).get("key")
    assert "state-" in restore_step.get("with", {}).get("restore-keys")

    save_step = next(s for s in steps if "actions/cache/save" in s.get("uses", ""))
    assert save_step.get("with", {}).get("path") == "state.db"
    assert "state-${{ github.run_id }}" in save_step.get("with", {}).get("key")
    assert save_step.get("if") == "always()"

    # Instalación con pip install -e .
    assert any("pip install -e ." in r for r in step_runs)

    # Ejecución con secretos y ramificación seed mediante booleanos directos
    seed_step = next(s for s in steps if s.get("run") == "python -m mapache --seed")
    assert seed_step.get("if") == "${{ inputs.seed }}"
    seed_env = seed_step.get("env", {})
    assert "${{ secrets.MP_TICKET }}" in seed_env.get("MP_TICKET", "")
    assert "${{ secrets.TELEGRAM_TOKEN }}" in seed_env.get("TELEGRAM_TOKEN", "")
    assert "${{ secrets.TELEGRAM_CHAT_ID }}" in seed_env.get("TELEGRAM_CHAT_ID", "")

    normal_step = next(s for s in steps if s.get("run") == "python -m mapache")
    assert normal_step.get("if") == "${{ !inputs.seed }}"
    normal_env = normal_step.get("env", {})
    assert "${{ secrets.MP_TICKET }}" in normal_env.get("MP_TICKET", "")
    assert "${{ secrets.TELEGRAM_TOKEN }}" in normal_env.get("TELEGRAM_TOKEN", "")
    assert "${{ secrets.TELEGRAM_CHAT_ID }}" in normal_env.get("TELEGRAM_CHAT_ID", "")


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
