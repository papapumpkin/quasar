import unittest

import deployctl

SETTINGS = {"site": {"source": "public"},
            "target": {"host": "h.example", "path": "/srv/www/site", "region": "eu-west"},
            "auth": {"user": "publisher", "api_token": "t0k3n"}}


class DeployctlTest(unittest.TestCase):
    def test_plan_names_the_target(self):
        self.assertIn("upload to h.example:/srv/www/site (eu-west)", deployctl.plan(SETTINGS))

    def test_status_has_a_line_per_setting(self):
        lines = deployctl.status(SETTINGS)
        self.assertEqual(len(lines), 6)
        self.assertIn("target.host = h.example", lines)

    def test_status_hides_the_token(self):
        self.assertNotIn("t0k3n", "\n".join(deployctl.status(SETTINGS)))


if __name__ == "__main__":
    unittest.main()
