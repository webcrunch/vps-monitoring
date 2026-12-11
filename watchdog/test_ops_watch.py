"""Tests for ops-watch's decisions (no Docker needed): python3 -m unittest discover -s watchdog"""
import unittest

from ops_watch import decide

MIN = 60


def obs(health=None, sealed=False, disk=50.0):
    return {"health": health or {}, "vault_sealed": sealed, "disk_pct": disk}


def run(steps, state=None):
    """steps: [(minute, obs)] -> list of actions per step, and the final state."""
    out = []
    for minute, o in steps:
        state, actions = decide(state, o, minute * MIN)
        out.append(actions)
    return out, state


def kinds(actions):
    return [a[0] for a in actions]


class Containers(unittest.TestCase):
    def test_unhealthy_under_ten_minutes_does_nothing(self):
        out, _ = run([(0, obs({"app": ("a1", "unhealthy")})), (9, obs({"app": ("a1", "unhealthy")}))])
        self.assertEqual(out, [[], []])

    def test_restarted_after_ten_minutes_with_a_message(self):
        out, _ = run([(0, obs({"app": ("a1", "unhealthy")})), (10, obs({"app": ("a1", "unhealthy")}))])
        self.assertEqual(kinds(out[1]), ["restart", "message"])
        self.assertEqual(out[1][0], ("restart", "app"))
        self.assertIn("1/3", out[1][1][1])

    def test_healthy_again_after_a_restart_says_so_once(self):
        u, h = obs({"app": ("a1", "unhealthy")}), obs({"app": ("a1", "healthy")})
        out, _ = run([(0, u), (10, u), (11, obs({"app": ("a1", "starting")})), (12, h), (13, h)])
        self.assertEqual(out[2], [])
        self.assertEqual(kinds(out[3]), ["message"])
        self.assertIn("frisk igen", out[3][0][1])
        self.assertEqual(out[4], [])

    def test_at_most_three_restarts_a_day_then_one_alert(self):
        u = obs({"app": ("a1", "unhealthy")})
        out, _ = run([(m, u) for m in range(0, 60)])
        restarts = [a for step in out for a in step if a[0] == "restart"]
        alerts = [a for step in out for a in step if a[0] == "message" and "Inga fler" in a[1]]
        self.assertEqual(len(restarts), 3)
        self.assertEqual(len(alerts), 1)

    def test_the_restart_budget_renews_after_a_day(self):
        u = obs({"app": ("a1", "unhealthy")})
        _, state = run([(m, u) for m in range(0, 60)])
        out, _ = run([(25 * 60, u), (25 * 60 + 10, u)], state)
        self.assertNotIn("restart", kinds(out[0]))  # the episode already gave up
        h = obs({"app": ("a1", "healthy")})
        out, _ = run([(25 * 60, h), (25 * 60 + 1, u), (25 * 60 + 11, u)], state)
        self.assertIn("restart", kinds(out[2]))

    def test_vault_is_never_restarted(self):
        u = obs({"vault": ("v1", "unhealthy")})
        out, _ = run([(m, u) for m in range(0, 30)])
        flat = [a for step in out for a in step]
        self.assertNotIn("restart", kinds(flat))
        self.assertEqual(len([a for a in flat if a[0] == "message"]), 1)

    def test_a_redeploy_starts_a_new_ten_minutes(self):
        out, _ = run([(0, obs({"app": ("a1", "unhealthy")})), (9, obs({"app": ("a2", "unhealthy")})),
                      (12, obs({"app": ("a2", "unhealthy")})), (19, obs({"app": ("a2", "unhealthy")}))])
        self.assertEqual(out[2], [])
        self.assertIn("restart", kinds(out[3]))

    def test_a_removed_container_is_forgotten(self):
        _, state = run([(0, obs({"app": ("a1", "unhealthy")})), (5, obs())])
        self.assertNotIn("app", state["containers"])


class VaultSeal(unittest.TestCase):
    def test_sealed_alerts_once_after_fifteen_minutes_and_clears(self):
        s, o = obs(sealed=True), obs(sealed=False)
        out, _ = run([(0, s), (14, s), (15, s), (16, s), (20, o), (21, o)])
        self.assertEqual(out[1], [])
        self.assertIn("låst", out[2][0][1])
        self.assertEqual(out[3], [])
        self.assertIn("upplåst", out[4][0][1])
        self.assertEqual(out[5], [])

    def test_unsealed_within_fifteen_minutes_is_silent(self):
        out, _ = run([(0, obs(sealed=True)), (10, obs(sealed=False)), (20, obs(sealed=False))])
        self.assertEqual(out, [[], [], []])

    def test_unknown_status_changes_nothing(self):
        out, _ = run([(0, obs(sealed=True)), (10, obs(sealed=None)), (15, obs(sealed=True))])
        self.assertEqual(kinds(out[2]), ["message"])


class Disk(unittest.TestCase):
    def test_alert_at_85_clear_under_80_not_in_between(self):
        out, _ = run([(0, obs(disk=84)), (1, obs(disk=86)), (2, obs(disk=90)), (3, obs(disk=82)), (4, obs(disk=79))])
        self.assertEqual(out[0], [])
        self.assertIn("86 %", out[1][0][1])
        self.assertEqual(out[2], [])
        self.assertEqual(out[3], [])
        self.assertIn("79 %", out[4][0][1])


if __name__ == "__main__":
    unittest.main()
