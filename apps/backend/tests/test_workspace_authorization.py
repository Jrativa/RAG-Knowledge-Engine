from itertools import product
from typing import cast

from knowledge_engine.workspaces.authorization import (
    Permission,
    has_permission,
    permits_membership_change,
)


def test_workspace_permission_matrix_is_explicit_and_denies_unknowns() -> None:
    expected: dict[str | None, set[str]] = {
        "owner": {
            "workspace:read",
            "workspace:update",
            "members:read",
            "members:manage",
            "service_accounts:manage",
            "api_keys:manage",
            "ownership:transfer",
            "knowledge_bases:read",
            "retrieval:query",
            "documents:read",
            "evaluations:read",
            "knowledge_bases:create",
            "knowledge_bases:update",
            "knowledge_bases:write",
            "documents:write",
            "evaluations:write",
            "knowledge_bases:delete",
        },
        "admin": {
            "workspace:read",
            "workspace:update",
            "members:read",
            "members:manage",
            "service_accounts:manage",
            "api_keys:manage",
            "knowledge_bases:read",
            "retrieval:query",
            "documents:read",
            "evaluations:read",
            "knowledge_bases:create",
            "knowledge_bases:update",
            "knowledge_bases:write",
            "documents:write",
            "evaluations:write",
            "knowledge_bases:delete",
        },
        "editor": {
            "workspace:read",
            "members:read",
            "knowledge_bases:read",
            "retrieval:query",
            "documents:read",
            "evaluations:read",
            "knowledge_bases:create",
            "knowledge_bases:update",
            "knowledge_bases:write",
            "documents:write",
            "evaluations:write",
        },
        "viewer": {
            "workspace:read",
            "members:read",
            "knowledge_bases:read",
            "retrieval:query",
            "documents:read",
            "evaluations:read",
        },
    }
    assert {permission.value for permission in Permission} == expected["owner"]
    for role in [*expected, "unknown", "Owner", "", None]:
        assert {
            permission.value
            for permission in Permission
            if has_permission(role, permission)
        } == expected.get(role, set())
        assert not has_permission(role, cast(Permission, "workspace:delete"))


def test_membership_policy_checks_the_current_and_proposed_roles() -> None:
    expected_targets: dict[str | None, set[str]] = {
        "owner": {"admin", "editor", "viewer"},
        "admin": {"editor", "viewer"},
        "editor": set(),
        "viewer": set(),
    }
    roles = [*expected_targets, "unknown", "", None]
    for actor, current, proposed in product(roles, repeat=3):
        targets = [role for role in (current, proposed) if role is not None]
        expected = bool(targets) and set(targets) <= expected_targets.get(actor, set())
        assert (
            permits_membership_change(
                actor, current_role=current, proposed_role=proposed
            )
            is expected
        ), (actor, current, proposed)
