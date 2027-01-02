import unittest
from unittest.mock import patch

from tools import ha_discover


class HaDiscoverSecurityMatrixTests(unittest.TestCase):
    def test_states_rejects_crlf_credentials_passwords_and_bad_ports_before_network(self):
        cases = [
            ("https://ha.example.invalid", "tok\r\nX-Inject: 1"),
            ("https://ha.example.invalid", "tok\x00bad"),
            ("https://ha.example.invalid", "   "),
            ("https://ha.example.invalid", None),
            ("https://ha.example.invalid\n", "tok"),
            ("https://ha.example.invalid ", "tok"),
            ("https://:secret@ha.example.invalid", "tok"),
            ("https://ha.example.invalid:0", "tok"),
            ("https://ha.example.invalid:99999", "tok"),
            (None, "tok"),
        ]
        with patch("tools.ha_discover.build_opener") as opener:
            for origin, cred in cases:
                with self.subTest(origin=origin, cred=repr(cred)):
                    with self.assertRaises(ValueError):
                        ha_discover.states(origin, cred)
            opener.assert_not_called()

    def test_candidate_strips_padded_credential_before_reflection_filter(self):
        token = "SecretHaTokenValue79"
        rows = [
            {"entity_id": "light.safe_lamp", "attributes": {"friendly_name": "客厅灯"}},
            {"entity_id": "light.leaked_lamp", "attributes": {"friendly_name": f"Lamp {token}"}},
            {"entity_id": f"light.{token.lower()}", "attributes": {"friendly_name": "台灯"}},
        ]
        draft = ha_discover.candidate(rows, f"  {token}  ")
        self.assertEqual(list(draft["devices"].keys()), ["light.safe_lamp"])


if __name__ == "__main__":
    unittest.main()
