from agent.run_error_contract import build_run_error, build_run_error_from_result


def test_known_run_errors_have_stable_recovery_contracts():
    expected = {
        "billing": (False, "switch_model_or_contact_admin"),
        "rate_limit": (True, "retry_later"),
        "auth": (False, "contact_admin"),
        "timeout": (True, "retry_later"),
        "context_overflow": (False, "shorten_context"),
        "content_policy_blocked": (False, "rephrase"),
    }

    for reason, (retryable, action) in expected.items():
        contract = build_run_error(reason, run_id="run_test")
        assert contract["error_code"] == reason
        assert contract["retryable"] is retryable
        assert contract["action"] == action
        assert contract["support_id"] == "run_test"
        assert contract["error_message"]


def test_unknown_error_does_not_expose_provider_message():
    secret_upstream_text = "provider rejected sk-live-secret-value"
    contract = build_run_error(error=RuntimeError(secret_upstream_text), run_id="run_safe")

    assert contract["error_code"] == "unknown"
    assert secret_upstream_text not in contract["error_message"]
    assert contract["support_id"] == "run_safe"


def test_agent_result_uses_existing_failure_reason_instead_of_reclassifying_text():
    contract = build_run_error_from_result(
        {
            "failed": True,
            "failure_reason": "billing",
            "error": "opaque provider wording",
        },
        run_id="run_billing",
    )

    assert contract["error_code"] == "billing"
    assert contract["retryable"] is False
    assert "opaque provider wording" not in contract["error_message"]

