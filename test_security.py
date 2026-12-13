"""Unit tests for deterministic DLP redaction in security.py."""
import json
import os
import sys
import unittest
from unittest.mock import patch

# Add project root to path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from security import _luhn, redact_text, redact_tree


class TestRedactText(unittest.TestCase):
    """Test cases for redact_text and pattern matching."""

    def test_private_keys_redacted(self):
        rsa_key = "-----BEGIN RSA PRIVATE KEY-----\nMIIEowIBAAKCAQEA\n-----END RSA PRIVATE KEY-----"
        ec_key = "-----BEGIN EC PRIVATE KEY-----\nMHcCAQEEIA==\n-----END EC PRIVATE KEY-----"
        counts = {}
        self.assertEqual(redact_text(rsa_key, counts), "[REDACTED:PRIVATE_KEY]")
        self.assertEqual(redact_text(ec_key, counts), "[REDACTED:PRIVATE_KEY]")
        self.assertEqual(counts, {"PRIVATE_KEY": 2})

    def test_credentials_redacted(self):
        counts = {}
        text = 'api_key=sk_live_12345 password: "my secret" client_secret=\'abc_def\''
        result = redact_text(text, counts)
        self.assertEqual(
            result,
            "[REDACTED:CREDENTIAL] [REDACTED:CREDENTIAL] [REDACTED:CREDENTIAL]",
        )
        self.assertEqual(counts, {"CREDENTIAL": 3})

    def test_bearer_token_redacted(self):
        counts = {}
        text = "Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.payload.sig=="
        result = redact_text(text, counts)
        self.assertEqual(result, "Authorization: [REDACTED:BEARER_TOKEN]")
        self.assertEqual(counts, {"BEARER_TOKEN": 1})

    def test_aws_access_keys_redacted(self):
        counts = {}
        text = "primary=AKIAIOSFODNN7EXAMPLE temp=ASIAIOSFODNN7EXAMPLE"
        result = redact_text(text, counts)
        self.assertEqual(result, "primary=[REDACTED:AWS_ACCESS_KEY] temp=[REDACTED:AWS_ACCESS_KEY]")
        self.assertEqual(counts, {"AWS_ACCESS_KEY": 2})

    def test_github_and_slack_tokens_redacted(self):
        counts = {}
        gh = "ghp_" + ("a1B2c3D4e5" * 3)
        slack = "xoxb-1234567890-abcdefghij"
        result = redact_text(f"gh={gh} slack={slack}", counts)
        self.assertEqual(result, "gh=[REDACTED:GITHUB_TOKEN] slack=[REDACTED:SLACK_TOKEN]")
        self.assertEqual(counts, {"GITHUB_TOKEN": 1, "SLACK_TOKEN": 1})

    def test_ssn_redacted_and_invalid_area_ignored(self):
        counts = {}
        self.assertEqual(redact_text("SSN 123-45-6789", counts), "SSN [REDACTED:SSN]")
        self.assertEqual(redact_text("SSN 123 45 6789", counts), "SSN [REDACTED:SSN]")
        self.assertEqual(counts, {"SSN": 2})

        # Invalid SSN area numbers (000, 666, 9xx) must not be redacted
        clean_counts = {}
        invalid = "refs 000-12-3456 666-12-3456 900-12-3456"
        self.assertEqual(redact_text(invalid, clean_counts), invalid)
        self.assertEqual(clean_counts, {})

    def test_email_redacted(self):
        counts = {}
        text = "Contact alice@example.com or bob.smith+dev@corp.co.uk"
        result = redact_text(text, counts)
        self.assertEqual(result, "Contact [REDACTED:EMAIL] or [REDACTED:EMAIL]")
        self.assertEqual(counts, {"EMAIL": 2})

    def test_phone_redacted(self):
        counts = {}
        text = "Call (555) 123-4567 or +1-555-987-6543"
        result = redact_text(text, counts)
        self.assertEqual(result, "Call [REDACTED:PHONE] or [REDACTED:PHONE]")
        self.assertEqual(counts, {"PHONE": 2})

    def test_valid_payment_cards_redacted(self):
        counts = {}
        self.assertEqual(redact_text("card 4111 1111 1111 1111", counts), "card [REDACTED:PAYMENT_CARD]")
        self.assertEqual(redact_text("card 4532015112830366", counts), "card [REDACTED:PAYMENT_CARD]")
        self.assertEqual(counts, {"PAYMENT_CARD": 2})

    def test_luhn_helper(self):
        self.assertTrue(_luhn("4111 1111 1111 1111"))
        self.assertFalse(_luhn("4111 1111 1111 1112"))
        self.assertFalse(_luhn("411111111111"))  # 12 digits: too short

    def test_non_sensitive_values_not_redacted(self):
        # 16-digit card-like numbers that fail Luhn check must not be redacted
        # Non-sensitive order IDs and plain prose must not be redacted
        cases = [
            "Failed Luhn 4111-1111-1111-1112",
            "Failed Luhn 4111 1111 1111 1112",
            "Order ORD-904218 shipped to warehouse 42",
            "Invoice #88442211 confirmed for 3 items",
        ]
        for sample in cases:
            counts = {}
            self.assertEqual(redact_text(sample, counts), sample)
            self.assertEqual(counts, {})

    def test_custom_patterns_and_secret_phrases(self):
        env = {
            "MCP_DLP_CUSTOM_PATTERNS": json.dumps({"EMPLOYEE_ID": r"\bEMP-[0-9]{6}\b"}),
            "MCP_DLP_SECRET_PHRASES": json.dumps(["Project Apollo"]),
        }
        with patch.dict(os.environ, env, clear=False):
            counts = {}
            result = redact_text("EMP-123456 works on project apollo", counts)
            self.assertEqual(result, "[REDACTED:EMPLOYEE_ID] works on [REDACTED:PROPRIETARY]")
            self.assertEqual(counts, {"EMPLOYEE_ID": 1, "PROPRIETARY": 1})

    @unittest.expectedFailure
    def test_ten_digit_order_number_not_redacted_as_phone(self):
        # Known bug: PHONE pattern has optional separators so bare 10-digit numbers match.
        counts = {}
        text = "Order 1234567890 confirmed"
        self.assertEqual(redact_text(text, counts), text)

    @unittest.expectedFailure
    def test_thirteen_digit_invalid_luhn_not_redacted(self):
        # Known bug: PHONE pattern matches 13-digit numbers before CARD runs.
        counts = {}
        text = "Reference 4111111111112"
        self.assertEqual(redact_text(text, counts), text)

    @unittest.expectedFailure
    def test_thirteen_digit_valid_card_labeled_payment_card(self):
        # Known bug: 13-digit valid Luhn card is matched by PHONE before CARD.
        counts = {}
        redact_text("Card 4111111111111", counts)
        self.assertEqual(counts, {"PAYMENT_CARD": 1})

    @unittest.expectedFailure
    def test_bare_token_key_redacted_as_credential(self):
        # Known bug: CREDENTIAL pattern matches access_token/refresh_token but not bare token=.
        counts = {}
        result = redact_text("token=supersecret123", counts)
        self.assertEqual(result, "[REDACTED:CREDENTIAL]")


class TestRedactTree(unittest.TestCase):
    """Test cases for redact_tree on nested JSON-like structures."""

    def test_sensitive_keys_redacted(self):
        payload = {
            "user": "alice",
            "password": "hunter2",
            "api_key": "abc",
            "authorization": "raw-header",
            "credit_card": "not-a-card-string",
        }
        counts = {}
        result = redact_tree(payload, counts)
        self.assertEqual(
            result,
            {
                "user": "alice",
                "password": "[REDACTED:SENSITIVE_FIELD]",
                "api_key": "[REDACTED:SENSITIVE_FIELD]",
                "authorization": "[REDACTED:SENSITIVE_FIELD]",
                "credit_card": "[REDACTED:SENSITIVE_FIELD]",
            },
        )
        self.assertEqual(counts, {"SENSITIVE_FIELD": 4})

    def test_empty_values_under_sensitive_keys_preserved(self):
        payload = {
            "password": None,
            "secret": "",
            "token": [],
            "credential": {},
        }
        counts = {}
        self.assertEqual(redact_tree(payload, counts), payload)
        self.assertEqual(counts, {})

    def test_nested_lists_dicts_and_primitives(self):
        payload = {
            "items": [
                {"note": "Email alice@example.com", "count": 5, "ok": True},
                {"note": "Invoice #88442211", "ratio": 1.5, "empty": None},
            ]
        }
        counts = {}
        result = redact_tree(payload, counts)
        self.assertEqual(
            result,
            {
                "items": [
                    {"note": "Email [REDACTED:EMAIL]", "count": 5, "ok": True},
                    {"note": "Invoice #88442211", "ratio": 1.5, "empty": None},
                ]
            },
        )
        self.assertEqual(counts, {"EMAIL": 1})


if __name__ == "__main__":
    unittest.main()
