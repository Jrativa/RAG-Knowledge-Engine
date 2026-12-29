from uuid import uuid4

import pytest

from knowledge_engine.evaluation.runner import (
    EvaluationTimeLimit,
    EvaluationUnavailable,
    InvalidEvaluation,
)
from knowledge_engine.identity.principal import ServicePrincipal
from knowledge_engine.service_accounts.models import InvalidServiceCredential
from knowledge_engine.workers.evaluation import _failure, requester
from knowledge_engine.workspaces.models import (
    WorkspaceConflict,
    WorkspaceForbidden,
    WorkspaceNotFound,
)


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (InvalidEvaluation("too big"), ("invalid_evaluation", False)),
        (WorkspaceConflict("changed"), ("corpus_changed", False)),
        (WorkspaceForbidden("no"), ("access_revoked", False)),
        (WorkspaceNotFound("gone"), ("access_revoked", False)),
        (InvalidServiceCredential(), ("access_revoked", False)),
        (EvaluationTimeLimit("slow"), ("time_limit", False)),
        (EvaluationUnavailable("busy"), ("evaluation_failed", True)),
        (RuntimeError("document text"), ("evaluation_failed", True)),
    ],
)
def test_failures_map_to_codes_and_retries(
    error: Exception, expected: tuple[str, bool]
) -> None:
    assert _failure(error) == expected


def test_requester_rebuilds_the_principal() -> None:
    human, workspace, account, key = uuid4(), uuid4(), uuid4(), uuid4()
    assert (
        requester(
            {
                "requested_by": str(human),
                "workspace_id": str(workspace),
                "service_account_id": None,
                "service_key_id": None,
            }
        )
        == human
    )
    assert requester(
        {
            "requested_by": None,
            "workspace_id": str(workspace),
            "service_account_id": str(account),
            "service_key_id": str(key),
        }
    ) == ServicePrincipal(account, workspace, key)
