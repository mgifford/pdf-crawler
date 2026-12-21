"""Offline end-to-end cancellation and checkpoint recovery experiment."""

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))

import scan_state_experiment  # noqa: E402


def test_cancellation_experiment_recovers_after_durable_checkpoint():
    result = scan_state_experiment.run_experiment()
    assert result["passed"] is True
    checks = result["checks"]
    assert checks["first_worker_acquired"] is True
    assert checks["early_takeover_blocked"] is True
    assert checks["expired_takeover_succeeded"] is True
    assert checks["old_worker_fenced"] is True
    assert checks["remaining_batch_only"] is True
    assert checks["no_duplicate_completion"] is True
    assert checks["complete_after_publication"] is True
    assert checks["cancelled_before_checkpoint_not_blocking"] is True
    assert result["summary"]["counts"]["completed"] == 2
    assert result["summary"]["counts"]["pending"] == 0
    assert result["summary"]["checkpoint_records"] >= 2
