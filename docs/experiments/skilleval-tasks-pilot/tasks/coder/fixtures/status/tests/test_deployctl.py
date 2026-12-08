import unittest

import deployctl

SETTINGS = {"site": {"source": "public"},
            "target": {"host": "h.example", "path": "/srv/www/site", "region": "eu-west"},
            "auth": {"user": "publisher", "api_token": "t0k3n"}}


class DeployctlTest(unittest.TestCase):
    def test_plan_names_the_target(self):
        self.assertIn("upload to h.example:/srv/www/site (eu-west)", deployctl.plan(SETTINGS))


if __name__ == "__main__":
    unittest.main()
