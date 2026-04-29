from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from types import SimpleNamespace


def _load_run_script_module():
    script_path = Path(__file__).resolve().parents[1] / "scripts" / "run_temperature_live_daemon.py"
    spec = spec_from_file_location("run_temperature_live_daemon_script", script_path)
    assert spec is not None
    assert spec.loader is not None
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_run_temperature_live_daemon_returns_zero_for_manual_stop() -> None:
    module = _load_run_script_module()

    exit_code = module._exit_code_from_report(
        SimpleNamespace(final_status="STOPPED", stop_reason="manual_stop")
    )

    assert exit_code == 0


def test_run_temperature_live_daemon_restarts_after_non_manual_stop() -> None:
    module = _load_run_script_module()

    exit_code = module._exit_code_from_report(
        SimpleNamespace(final_status="STOPPED", stop_reason="max_cycles_reached")
    )

    assert exit_code == 3


def test_run_temperature_live_daemon_returns_error_for_non_stopped_report() -> None:
    module = _load_run_script_module()

    exit_code = module._exit_code_from_report(
        SimpleNamespace(final_status="EMERGENCY_STOP", stop_reason=None)
    )

    assert exit_code == 2


def test_run_temperature_live_daemon_uses_short_output_for_manual_stop() -> None:
    module = _load_run_script_module()

    output = module._report_output(
        SimpleNamespace(final_status="STOPPED", stop_reason="signal:2")
    )

    assert output == "temperature live daemon stopped status=STOPPED reason=signal:2"
